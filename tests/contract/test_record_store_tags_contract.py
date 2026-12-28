"""Shared SQL and fake `RecordStore` behavior for the tag-everyone flag: what `find_edited` reads
back of the earlier version, so an edit's gate can tell adding the tag from keeping it."""

# ruff: noqa: F811 - pytest resolves the imported fixture names.
from __future__ import annotations

import dataclasses

from nora.domain.models import EditTarget
from tests.contract.test_record_store_contract import (  # noqa: F401 - fixtures used by name
    _edit,
    _msg,
    _record_db,
    store,
)


async def _found(store):
    return await store.find_edited(
        conversation_id="g1", target=EditTarget(sent_ts=1), sender_id="+852111")


async def test_a_message_remembers_whether_it_tagged_everyone(store):
    for ts, everyone in ((1, True), (2, False)):
        await store.append(message=dataclasses.replace(
            _msg(ts=ts), tags_everyone=everyone))
        found = await store.find_edited(
            conversation_id="g1", target=EditTarget(sent_ts=ts), sender_id="+852111")
        assert found is not None and found.tags_everyone is everyone


async def test_the_newest_edit_decides_the_earlier_version_not_the_original(store):
    row = await store.append(message=dataclasses.replace(_msg(body="a"), tags_everyone=True))
    await store.append_edit(message_id=row, message=dataclasses.replace(
        _edit("b", 5), tags_everyone=False))

    found = await _found(store)

    assert found is not None and found.tags_everyone is False


async def test_an_edit_that_could_not_carry_tags_records_unknown(store):
    """`EditTarget.mentions_known=False`: the platform never said the edit tagged nobody, and a
    raw event that happens to use the flag's name does not answer for it."""
    row = await store.append(message=dataclasses.replace(_msg(body="a"), tags_everyone=True))
    await store.append_edit(message_id=row, message=dataclasses.replace(
        _edit("b", 5), raw={"tags_everyone": True},
        edit_of=EditTarget(sent_ts=1, mentions_known=False)))

    found = await _found(store)

    assert found is not None and found.tags_everyone is None
