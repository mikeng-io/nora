"""Several documents seen in one read, as each is seen alone: the same two implementations as
`test_document_store_contract.py`."""

from __future__ import annotations

from uuid import uuid4

from tests.contract.test_document_store_contract import OTHER_ROOM, ROOM, _make
from tests.contract.test_document_store_contract import store as store


async def test_several_documents_are_seen_together_as_each_is_alone(store):
    seen = [await _make(store), await _make(store, created_by="mia", room=OTHER_ROOM),
            await _make(store, created_by="mia"), uuid4()]
    gone = await _make(store)
    assert await store.set_state(document_id=gone, state="deleted", set_by="ken")
    rooms = frozenset({ROOM})

    among = await store.visible_among(
        document_ids=frozenset({*seen, gone}), person_id="ken", rooms=rooms)

    alone = [await store.get_visible(document_id=key, person_id="ken", rooms=rooms)
             for key in (*seen, gone)]
    assert {s.id for s in among} == {seen[0], seen[2]}
    assert {s.id: s for s in among} == {d.summary.id: d.summary for d in alone if d}
    assert await store.visible_among(document_ids=frozenset(), person_id="ken", rooms=rooms) == ()
