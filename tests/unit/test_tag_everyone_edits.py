"""An edit and tagging everyone: only an edit that newly adds the tag opens a turn.

Drives the real `IngestPipeline` over `FakeRecordStore`, the way `test_ingest_edit_path` does;
the store's own half (what `find_edited` reads back) is in `test_record_store_tags_contract`.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.domain.identity import BoundAccount, Identifier
from nora.domain.models import EditTarget, NormalizedMessage, PersonRef
from nora.ingest.pipeline import IngestPipeline
from nora.ingest.policy import CompositePolicy, MentionPolicy
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import permissive_policy
from nora.testing import FakeRecordStore

NORA = "+852999"
ORIGINAL = EditTarget(sent_ts=1)


def _persons() -> Persons:
    miles = BoundAccount(
        person_id="miles", platform="signal",
        identifiers=frozenset({Identifier(platform="signal", kind="phone", value="+852111")}),
    )
    return Persons(
        by_person={"miles": PersonRef(person_id="miles", name="Miles")},
        index={("signal", "+852111"): "miles"}, _accounts={("signal", "+852111"): miles},
    )


def _msg(body: str, *, ts: int = 1, everyone: bool = False,
         mentions: frozenset[str] = frozenset()) -> NormalizedMessage:
    return NormalizedMessage(
        platform="signal", conversation_id="g1", conversation_type="group",
        sender_id="+852111", sender_name="Miles", timestamp=ts, body=body, raw={"v": body},
        mentions=mentions, tags_everyone=everyone,
    )


def _edit(body: str, *, ts: int = 5, everyone: bool = False,
          mentions: frozenset[str] = frozenset(),
          target: EditTarget = ORIGINAL) -> NormalizedMessage:
    return dataclasses.replace(
        _msg(body, ts=ts, everyone=everyone, mentions=mentions), edit_of=target)


def _pipeline(store: FakeRecordStore, metrics: Metrics | None = None) -> IngestPipeline:
    return IngestPipeline(
        record_store=store,
        access=IdentityAccess.for_files(persons=_persons(), policy=permissive_policy()),
        policy=CompositePolicy((MentionPolicy(frozenset({NORA})),)),
        allowlist=permissive_policy(),
        metrics=metrics or Metrics(),
        spawn=lambda coro: coro.close(),
    )


async def _decision(pipe: IngestPipeline, message: NormalizedMessage) -> Any:
    result = await pipe.run(message=message)
    return result.decision


async def test_an_edit_that_adds_tagging_everyone_wakes_her():
    store = FakeRecordStore()
    await store.append(message=_msg("dinner at 7"), person_id="miles")

    decision = await _decision(_pipeline(store), _edit("@all dinner at 7", everyone=True))

    assert decision is not None and decision.engage is True
    assert decision.reason == "everyone"


async def test_an_edit_that_keeps_the_tag_opens_no_second_turn():
    """Positive control: the edit above engages. Here the earlier version already tagged
    everyone, so correcting its typo is not a new address."""
    store = FakeRecordStore()
    await store.append(message=_msg("@all dinner at 7", everyone=True), person_id="miles")

    decision = await _decision(_pipeline(store), _edit("@all dinner at 8", everyone=True))

    assert decision is not None and decision.engage is False
    assert decision.reason == "edit_already_addressed"


async def test_an_edit_that_changes_nothing_opens_no_turn_at_all():
    store = FakeRecordStore()
    metrics = Metrics()
    await store.append(message=_msg("@all dinner", everyone=True), person_id="miles")

    decision = await _decision(
        _pipeline(store, metrics), _edit("@all dinner", ts=1, everyone=True))

    assert decision is None
    assert metrics.get("nora_ingest_outcomes_total", outcome="edit_unchanged") == 1


async def test_an_edit_that_only_adds_the_tag_is_a_change_not_a_duplicate():
    """Same text, the tag added: recorded as an edit, and it wakes her."""
    store = FakeRecordStore()
    await store.append(message=_msg("dinner"), person_id="miles")

    decision = await _decision(_pipeline(store), _edit("dinner", everyone=True))

    assert [e["body"] for e in store.edits] == ["dinner"]
    assert decision is not None and decision.engage is True


async def test_an_edit_that_removes_the_tag_opens_no_turn():
    store = FakeRecordStore()
    await store.append(message=_msg("@all dinner", everyone=True), person_id="miles")

    decision = await _decision(_pipeline(store), _edit("dinner"))

    assert decision is not None and decision.engage is False


async def test_adding_the_tag_to_a_version_stored_before_the_flag_does_not_wake_her():
    """What the earlier version tagged was never kept, so adding cannot be told from keeping."""
    store = FakeRecordStore()
    await store.append(message=_msg("dinner"), person_id="miles")
    store.rows[0]["raw_json"] = json.dumps({"v": "dinner"})

    decision = await _decision(_pipeline(store), _edit("@all dinner", everyone=True))

    assert decision is not None and decision.engage is False
    assert decision.reason == "edit_previous_unknown"


@pytest.mark.parametrize("everyone", [False, True])
async def test_her_own_tag_still_wakes_on_a_version_stored_before_the_flag(everyone):
    """An unknown earlier tag-everyone never hides her own tag, added alone or beside it."""
    store = FakeRecordStore()
    await store.append(message=_msg("dinner"), person_id="miles")
    store.rows[0]["raw_json"] = json.dumps({"v": "dinner"})

    decision = await _decision(
        _pipeline(store), _edit("dinner", mentions=frozenset({NORA}), everyone=everyone))

    assert decision is not None and decision.engage is True
    assert decision.reason == "mention"


async def test_an_edit_that_cannot_carry_tags_inherits_the_originals_and_stores_none():
    """An Instagram edit delta carries no mentions: the original's tag stands for the gate, and the
    stored edit says unknown rather than «no tag»."""
    store = FakeRecordStore()
    await store.append(message=_msg("@all dinner", everyone=True), person_id="miles")
    blind = dataclasses.replace(
        _edit("@all dinner at 8"), edit_of=EditTarget(sent_ts=1, mentions_known=False))

    decision = await _decision(_pipeline(store), blind)

    assert decision is not None and decision.reason == "edit_already_addressed"
    assert "tags_everyone" not in json.loads(store.edits[0]["raw_json"])
