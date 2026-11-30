"""Filtered Standing pagination through the registered transcript tool."""

import re
from datetime import UTC, datetime

from nora.domain.media import MediaBlob
from nora.domain.standing_ledger import LedgerOp
from nora.infra.sql.audit import SqlRecordStore
from tests.infra.test_standing_ledger import (
    frame,
    ledger,  # noqa: F401
    ledger_db,  # noqa: F401
    ledger_url,  # noqa: F401
    message,
    target,
    toolset,
)


async def test_filtered_standing_transcript_pages_through_registered_tool(ledger, ledger_db):  # noqa: F811
    image = (MediaBlob(sha256="a1" * 32, media_type="image/png", size=4),)
    await message(ledger_db, n=1, blobs=image)
    first = await message(ledger_db, n=2, blobs=image)
    await message(ledger_db, n=3)
    await message(ledger_db, n=4, blobs=image)
    await message(ledger_db, "room-b", n=5, blobs=image)
    await message(ledger_db, n=6, blobs=image)
    hidden = await message(ledger_db, n=7, blobs=image)
    last = await message(ledger_db, n=8, blobs=image)
    await message(ledger_db, n=9, blobs=image)
    got = await ledger.apply(
        LedgerOp("open", "thread", subject="Reference", scope="unit", message_ids=(first, last)),
        target=target(), shown=frame(first, last), now_ms=9000,
    )
    assert got.entry is not None
    await SqlRecordStore(ledger_db).hide_message(message_id=hidden, now_ms=10_000)
    tools = await toolset(ledger, ledger_db, clock=lambda: datetime.fromtimestamp(7.5, UTC))
    load = tools["load_transcript"]
    filter_args = {"thread": got.entry.id, "kind": "image", "limit": 2}
    page = await load(**filter_args)
    assert [row["body"] for row in page["messages"]] == ["Generated topic 4", "Generated topic 6"]
    assert "Older matching messages" in page["note"]
    cursor = re.search(r'before="([^"]+)"', page["note"])[1]
    older = await load(**filter_args, before=cursor)
    assert [row["body"] for row in older["messages"]] == ["Generated topic 2"]
    assert "note" not in older
    empty = await load(thread=got.entry.id, kind="audio")
    assert empty["messages"] == [] and "status" not in empty
    assert "No matching messages" in empty["note"]

    unwired = await toolset(None, ledger_db)
    unavailable = await unwired["load_transcript"](**filter_args)
    assert unavailable["status"] == "unavailable" and unavailable["messages"] == []
