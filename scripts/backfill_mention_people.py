"""Fill retained mention links with the configured identity backend."""

import argparse
import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path

import sqlalchemy as sa

from nora.app.composition_readers import graph_read_dependencies
from nora.config import load
from nora.domain.models import parse_mentions_json
from nora.infra.sql.graph_revocations import graph_visible, visible_message_parent
from nora.infra.sql.item_registration import ItemPointers, RegistrationScope
from nora.infra.sql.record_insert import resolve_mention_people
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES


async def backfill(path: Path) -> None:
    async with AsyncExitStack() as stack:
        policy, persons, engine, access = await graph_read_dependencies(
            stack, load(path, require_secrets=False),
        )
        scope = RegistrationScope(policy, persons, access=access)
        for table in (MESSAGES, MESSAGE_EDIT):
            c = table.c
            query = sa.select(table).where(
                c.mention_persons_json.is_(None), c.mentions_json.is_not(None),
                c.state == "live", graph_visible(table),
            )
            if table is MESSAGE_EDIT:
                query = query.add_columns(MESSAGES.c.platform).join(
                    MESSAGES, c.message_id == MESSAGES.c.id,
                ).where(visible_message_parent())
            else:
                query = query.where(c.mentions_json != "[]", MESSAGES.c.hidden_at.is_(None))
            async with engine.begin() as conn, conn.stream(query.with_for_update(of=table)) as rows:
                async for row in rows:
                    mentions = parse_mentions_json(row.mentions_json)
                    if mentions is None:
                        continue
                    resolved = await resolve_mention_people(
                        row.platform, mentions, access.resolve_ref
                    )
                    await conn.execute(
                        table.update().where(c.id == row.id).values(mention_persons_json=resolved)
                    )
                    if row.graph_id and resolved and (people := tuple(json.loads(resolved))):
                        pointers = ItemPointers(
                            row.graph_id, row.unit, people, None, row.occurred_at, row.asserted_at,
                        )
                        await scope.write_about_in(conn, (pointers,))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    asyncio.run(backfill(parser.parse_args().config))
