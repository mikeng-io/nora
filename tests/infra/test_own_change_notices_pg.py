"""A change of what somebody alone reads is published through Postgres and told to them alone."""

from __future__ import annotations

import asyncio
from typing import Any

from nora.domain.changes import CHANGES_CHANNEL, decode_change, management_notice
from nora.infra.sql.changes import publish_alone
from nora.infra.sql.engine import connect_listener, create_sql_engine, listen_dsn
from nora.people import OwnChangeAudience


async def test_a_change_of_ones_proofs_is_heard_and_told_to_nobody_else(
    clean_pg_url: str,
) -> None:
    heard: asyncio.Queue[str] = asyncio.Queue()

    def _hear(_conn: Any, _pid: int, _channel: str, payload: str) -> None:
        heard.put_nowait(payload)

    engine = create_sql_engine(clean_pg_url)
    conn = await connect_listener(listen_dsn(clean_pg_url), "generated-listener")
    try:
        await conn.add_listener(CHANGES_CHANNEL, _hear)
        await publish_alone(engine, management_notice("proofs", person="person-ada"))
        change = decode_change(await asyncio.wait_for(heard.get(), 15))
    finally:
        await conn.close()
        await engine.dispose()
    assert change is not None and change.collections == ("proofs",)
    mine, theirs = [await OwnChangeAudience().reach(who) for who in ("person-ada", "person-bea")]
    assert mine is not None and theirs is not None
    assert mine.sees(change) and not theirs.sees(change)
    assert not mine.lost_since(mine) and not mine.gained_since(mine)
