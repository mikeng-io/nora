"""Unit tests for restoring an earlier document revision: who may, and what each refusal stores."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.documents import RestoreResult, restore_revision
from nora.documents.check import Checked, check_document
from nora.domain.documents import RevisionIn
from nora.testing import FakeDocumentStore
from nora.testing.documents import FakeDocumentReaders

ROOM = ("signal", "generated-room")
MEMBER, STRANGER = "generated-member", "generated-stranger"


def _revision(title: str) -> RevisionIn:
    spec = {"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": [
        {"type": "Section", "props": {"title": title}, "children": [
            {"type": "Markdown", "props": {"text": f"text of {title}"}}]}]}}
    return RevisionIn(title=title, spec=spec, text=title, sha256="a" * 64, media=(),
                      written_by="tag:1")


class _ChangesFirst(FakeDocumentStore):
    """Another writer's change of state lands just before this one takes the document."""

    state: Any = None

    async def add_revision(self, **asked: Any) -> Any:
        if self.state is not None:
            await self.set_state(document_id=asked["document_id"], state=self.state,
                                 set_by="generated-other")
        return await super().add_revision(**asked)


async def _document(store: FakeDocumentStore) -> UUID:
    document = uuid4()
    await store.create(document_id=document, platform=ROOM[0], conversation_id=ROOM[1],
                       created_by="generated-writer", revision=_revision("First"))
    await store.add_revision(document_id=document, base_revision=1, revision=_revision("Second"))
    return document


async def _restore(
    store: FakeDocumentStore, document: UUID, person: str = MEMBER, check: Any = check_document,
) -> RestoreResult:
    async def rooms(asked: str) -> frozenset[tuple[str, str]]:
        return frozenset({ROOM}) if asked == MEMBER else frozenset()

    return await restore_revision(
        store=store, readers=FakeDocumentReaders(rooms), person_id=person,
        document_id=document, revision=1, base_revision=2, check=check)


async def test_a_person_who_may_not_read_a_document_restores_nothing() -> None:
    store = FakeDocumentStore()
    document = await _document(store)
    assert await _restore(store, document, STRANGER) == RestoreResult("not_found")
    assert await _restore(store, uuid4()) == RestoreResult("not_found")  # the same for no document
    assert len(await store.history(document_id=document)) == 2


async def test_a_checker_that_fails_is_unavailable_and_stores_nothing() -> None:
    store = FakeDocumentStore()
    document = await _document(store)
    result = await _restore(store, document, check=lambda _spec: Checked("error"))
    assert result == RestoreResult("unavailable")
    assert len(await store.history(document_id=document)) == 2


@pytest.mark.parametrize("state,answer", [("deleted", "not_found"), ("archived", "not_active")])
async def test_a_change_of_state_that_lands_first_wins(state: str, answer: str) -> None:
    store = _ChangesFirst()
    document = await _document(store)
    store.state = state
    assert (await _restore(store, document)).status == answer
    assert len(await store.history(document_id=document)) == 2
