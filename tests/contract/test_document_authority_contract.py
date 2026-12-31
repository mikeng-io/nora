"""The known-at cutoff of the `DocumentStore` contract, for a pass that reads as of its own
instant: the same two implementations as `test_document_store_contract.py`."""

from __future__ import annotations

from nora.testing.documents import named_in
from tests.contract.test_document_store_contract import (
    ROOM,
    _make,
)
from tests.contract.test_document_store_contract import (
    store as store,
)


async def test_autonomous_document_index_respects_known_at_cutoff(store):

    await _make(store, created_by="ken", room=ROOM, title="Generated known later")
    hidden = await store.list_room(
        platform=ROOM[0], conversation_ids=frozenset({ROOM[1]}), limit=5,
        reader=named_in("anybody", {ROOM}), as_of_ms=0,
    )
    current = await store.list_room(
        platform=ROOM[0], conversation_ids=frozenset({ROOM[1]}), limit=5,
        reader=named_in("anybody", {ROOM}),
    )
    assert hidden == () and len(current) == 1


async def test_a_document_written_in_the_cutoffs_own_millisecond_is_known(store):
    await _make(store, created_by="ken", room=ROOM, title="Generated just now")

    async def titles(as_of_ms):
        found = await store.list_room(
            platform=ROOM[0], conversation_ids=frozenset({ROOM[1]}), limit=5,
            reader=named_in("anybody", {ROOM}), as_of_ms=as_of_ms,
        )
        return [d.title for d in found], found

    _, (row,) = await titles(None)
    written_ms = int(row.updated_at.timestamp() * 1000)
    assert (await titles(written_ms))[0] == ["Generated just now"]
    assert (await titles(written_ms - 1))[0] == []

