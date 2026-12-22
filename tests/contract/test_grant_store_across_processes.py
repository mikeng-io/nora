"""Two `KetoGrantStore`s, each with its own client and session, on one real Keto: the asker never
sees the writer's in-process counters, so only what it reads from Keto keeps its answers whole."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Question,
    RegisteredResource,
    Statement,
    evaluate,
    expand,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import OutcomeStatus, Verdict, allowed
from nora.infra.ory.keto import KetoClient, RelationTuple
from nora.people.adapters.keto_grant_store import ANYONE_SUBJECT_ID, KetoGrantStore, is_stamp
from nora.testing.access_conformance import (
    ID_A,
    ID_B,
    S2,
    TREE,
    VERDICT_CASES,
    R,
    RegistryDescription,
    S,
    VerdictCase,
    allow,
    ask,
    deny,
)
from tests.contract.test_grant_store_contract import _run_with_stub
from tests.integration.managed_ory import keto_module as keto_module

_Version = tuple[RegistryDescription, tuple[Statement, ...]]

#: `R` moved from `S` to `S2`; every other resource stays where it is.
_MOVED = RegistryDescription(
    tuple(RegisteredResource(r.address, S2 if r.address == R else r.parent, r.retired)
          for r in TREE.resources),
    TREE.primary,
)
#: Two versions that both deny id-a speaking in `R`, whose old *anyone* allow beside the new
#: missing deny would allow it.
_MIXED: dict[str, tuple[_Version, _Version]] = {
    "anyone and a deny withdrawn": (
        (TREE, (allow(ANYONE, Action.SPEAK, R), deny(ID_A, Action.SPEAK, R))), (TREE, ()),
    ),
    "a room moved to another parent": (
        (TREE, (allow(ANYONE, Action.SPEAK, S), deny(ID_A, Action.SPEAK, S))),
        (_MOVED, (allow(ANYONE, Action.SPEAK, S), deny(ID_A, Action.SPEAK, S))),
    ),
}
_SPEAK = [ask(ID_A, Action.SPEAK, R)]
_SPEAK_GRANT = (allow(ID_A, Action.SPEAK, R),)


@asynccontextmanager
async def _stores(
    keto_module: tuple[str, str], asker: type[KetoClient] = KetoClient, **asker_options: Any,
) -> AsyncIterator[tuple[KetoGrantStore, KetoGrantStore]]:
    """The asker and the writer, as two processes would hold them."""
    read_url, write_url = keto_module
    trace_configs = asker_options.pop("trace_configs", None)
    async with (
        aiohttp.ClientSession(trace_configs=trace_configs) as asking,
        aiohttp.ClientSession() as writing,
    ):
        yield (
            KetoGrantStore(asker(session=asking, read_url=read_url, write_url=write_url,
                                 **asker_options)),
            KetoGrantStore(KetoClient(session=writing, read_url=read_url, write_url=write_url)),
        )


def _verdicts(questions: Sequence[Question], version: _Version) -> list[Verdict]:
    registry, statements = version
    return [
        Verdict.ALLOWED if evaluate(q, statements, registry) is ContractVerdict.ALLOWED
        else Verdict.DENIED
        for q in questions
    ]


@pytest.mark.parametrize("change", list(_MIXED))
async def test_another_process_writing_between_the_checks_never_mixes_two_versions(
    keto_module: tuple[str, str], change: str,
) -> None:
    old, new = _MIXED[change]
    between, written = asyncio.Event(), asyncio.Event()

    class _PausedBeforeLast(KetoClient):
        async def batch_check(self, tuples):
            if between.is_set():
                return await super().batch_check(tuples)
            head = await super().batch_check(tuples[:-1])
            between.set()
            await written.wait()
            return (*head, *await super().batch_check(tuples[-1:]))

    async with _stores(keto_module, _PausedBeforeLast) as (asker, writer):
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        asking = asyncio.create_task(asker.ask(_SPEAK, TREE))
        await between.wait()
        assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
        written.set()
        answer = await asyncio.wait_for(asking, 5)
    assert _verdicts(_SPEAK, old) == _verdicts(_SPEAK, new) == [Verdict.DENIED]
    assert [a.verdict for a in answer] == [Verdict.DENIED]


async def test_another_process_writing_between_chunks_never_mixes_two_versions(
    keto_module: tuple[str, str],
) -> None:
    old, new = _MIXED["anyone and a deny withdrawn"]
    questions = [*_SPEAK, ask(ID_B, Action.VIEW, R), ask(ID_B, Action.SPEAK, R)]
    between, written = asyncio.Event(), asyncio.Event()

    async def on_end(_session: Any, _context: Any, params: aiohttp.TraceRequestEndParams):
        if params.url.path == "/relation-tuples/batch/check" and not between.is_set():
            between.set()
            await written.wait()  # the next chunk is posted once the other process has written

    trace = aiohttp.TraceConfig()
    trace.on_request_end.append(on_end)
    async with _stores(keto_module, max_batch_size=2, trace_configs=[trace]) as (asker, writer):
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        asking = asyncio.create_task(asker.ask(questions, TREE))
        await between.wait()
        assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
        written.set()
        answer = await asyncio.wait_for(asking, 5)
    assert [a.verdict for a in answer] in (_verdicts(questions, old), _verdicts(questions, new))


async def test_an_answer_another_process_overtakes_every_round_is_unavailable(
    keto_module: tuple[str, str],
) -> None:
    flips = [True]

    class _Overtaken(KetoClient):
        async def batch_check(self, tuples):
            answers = await super().batch_check(tuples)
            flips.append(not flips[-1])
            statements = (allow(ID_A, Action.SPEAK, R),) if flips[-1] else ()
            assert (await writer.rebuild(TREE, statements)).status is OutcomeStatus.COMPLETE
            return answers

    async with _stores(keto_module, _Overtaken) as (asker, writer):
        assert (await writer.rebuild(TREE, (allow(ID_A, Action.SPEAK, R),))
                ).status is OutcomeStatus.COMPLETE
        answer = await asyncio.wait_for(asker.ask(_SPEAK, TREE), 5)
    assert [(a.verdict, a.detail) for a in answer] == [(Verdict.UNAVAILABLE, "grants-changing")]


async def test_another_process_writing_what_was_not_asked_costs_no_retry(
    keto_module: tuple[str, str],
) -> None:
    """Bob's grant changes after every round; id-a's answer is kept after two, both allowed."""
    flips = [True]
    both = (allow(ID_A, Action.SPEAK, R), allow(ID_B, Action.SPEAK, R))

    class _BobChanging(KetoClient):
        async def batch_check(self, tuples):
            answers = await super().batch_check(tuples)
            flips.append(not flips[-1])
            assert (await writer.rebuild(TREE, both if flips[-1] else both[:1])
                    ).status is OutcomeStatus.COMPLETE
            return answers

    async with _stores(keto_module, _BobChanging) as (asker, writer):
        assert (await writer.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        answer = await asyncio.wait_for(asker.ask(_SPEAK, TREE), 5)
    assert [a.verdict for a in answer] == [Verdict.ALLOWED]
    assert len(flips) - 1 == 2  # rounds asked: one, and the one that confirms it


_FAULTS: dict[str, tuple[dict[str, Any], list[Verdict]]] = {
    "item error": (
        {"results": [{"allowed": False, "error": "x"}, {"allowed": True}]},
        [Verdict.UNAVAILABLE, Verdict.ALLOWED],
    ),
    "malformed body": ({"results": "not-a-list"}, [Verdict.UNAVAILABLE, Verdict.UNAVAILABLE]),
}
_PAIR = [ask(ID_A, Action.MANAGE_GRANTS, R), ask(ID_B, Action.MANAGE_GRANTS, R)]


def _stamped(read: int) -> web.Response:
    """A stamp read that finds a new stamp every time: no round's stamp ever holds."""
    row = {"namespace": "Identity", "object": "grants", "relation": "stamp",
           "subject_id": f"stamp:{read}"}
    return web.json_response({"relation_tuples": [row], "next_page_token": ""})


@pytest.mark.parametrize("faulty_round", [1, 2])
@pytest.mark.parametrize("fault", list(_FAULTS))
async def test_an_unavailable_check_in_either_compared_round_is_unavailable(
    fault: str, faulty_round: int,
) -> None:
    body, expected = _FAULTS[fault]
    calls = {"check": 0, "stamp": 0}

    async def handler(request: web.Request) -> web.StreamResponse:
        if request.path == "/relation-tuples":
            calls["stamp"] += 1
            return _stamped(calls["stamp"])
        calls["check"] += 1
        if calls["check"] == faulty_round:
            return web.json_response(body)
        return web.json_response({"results": [{"allowed": True}, {"allowed": True}]})

    async for store, _ in _run_with_stub(handler):
        assert [a.verdict for a in await store.ask(_PAIR, TREE)] == expected


@pytest.mark.parametrize("unreadable", [1, 2, 3])
async def test_an_unreadable_stamp_is_unavailable(unreadable: int) -> None:
    """The stamp read before the checks, after them, or after the next round fails."""
    calls = {"check": 0, "stamp": 0}

    async def handler(request: web.Request) -> web.StreamResponse:
        if request.path == "/relation-tuples":
            calls["stamp"] += 1
            return web.Response(status=503) if calls["stamp"] == unreadable else _stamped(
                calls["stamp"])
        calls["check"] += 1
        return web.json_response({"results": [{"allowed": True}, {"allowed": True}]})

    async for store, _ in _run_with_stub(handler):
        answer = await store.ask(_PAIR, TREE)
    assert [a.verdict for a in answer] == [Verdict.UNAVAILABLE, Verdict.UNAVAILABLE]


async def test_another_process_writing_inside_one_check_is_caught(
    keto_module: tuple[str, str],
) -> None:
    """One check reads several rows; one that read some before a write and some after answers
    what neither version does, and the stamp has moved under it."""
    question = [ask(ID_A, Action.MANAGE_GRANTS, R)]
    held = (allow(ID_A, Action.MANAGE_GRANTS, S), deny(ID_A, Action.MANAGE_GRANTS, S))
    old, new = (TREE, held), (_MOVED, held)
    across = [True]

    class _ReadAcrossTheWrite(KetoClient):
        async def batch_check(self, tuples):
            if not across.pop():
                return await super().batch_check(tuples)
            across.append(False)
            assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
            return (allowed(),)  # the grant read from the old version, the block from the new

    async with _stores(keto_module, _ReadAcrossTheWrite) as (asker, writer):
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        answer = await asyncio.wait_for(asker.ask(question, TREE), 5)
    assert _verdicts(question, old) == _verdicts(question, new) == [Verdict.DENIED]
    assert [a.verdict for a in answer] == [Verdict.DENIED]


async def test_a_stamp_removed_with_a_write_is_seen_as_that_write(
    keto_module: tuple[str, str],
) -> None:
    """A writer that keeps no stamp clears it as foreign in the same transaction as its change."""
    old, _new = _MIXED["anyone and a deny withdrawn"]
    between, written = asyncio.Event(), asyncio.Event()

    class _PausedBeforeLast(KetoClient):
        async def batch_check(self, tuples):
            if between.is_set():
                return await super().batch_check(tuples)
            head = await super().batch_check(tuples[:-1])
            between.set()
            await written.wait()
            return (*head, *await super().batch_check(tuples[-1:]))

    async with _stores(keto_module, _PausedBeforeLast) as (asker, writer):
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        client = writer._client
        held = await client.all_tuples()
        assert isinstance(held, frozenset) and any(is_stamp(row) for row in held)
        asking = asyncio.create_task(asker.ask(_SPEAK, TREE))
        await between.wait()
        # What such a writer publishes for `_new`: the grants go, the containment stays.
        cleared = tuple(row for row in held if is_stamp(row) or row.relation.startswith(
            ("grant_", "deny_")))
        assert (await client.patch_tuples(deletes=cleared)).status is OutcomeStatus.COMPLETE
        written.set()
        answer = await asyncio.wait_for(asking, 5)
    assert [a.verdict for a in answer] == [Verdict.DENIED]


async def _stamps(store: KetoGrantStore) -> frozenset[RelationTuple]:
    held = await store._client.all_tuples()
    assert isinstance(held, frozenset)
    return frozenset(row for row in held if is_stamp(row))


async def test_a_publish_replaces_the_stamp_only_when_it_writes(
    keto_module: tuple[str, str],
) -> None:
    async with _stores(keto_module) as (store, _):
        assert (await store.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        first = await _stamps(store)
        assert len(first) == 1
        assert (await store.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        assert await _stamps(store) == first  # nothing to change, nothing written
        assert (await store.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        second = await _stamps(store)
        assert len(second) == 1 and second != first
        stray = RelationTuple("Identity", "grants", "stamp", subject_id="stamp:stray")
        assert (await store._client.patch_tuples(inserts=[stray])).status is (
            OutcomeStatus.COMPLETE)
        assert (await store.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        third = await _stamps(store)
        assert len(third) == 1 and not third & (second | {stray})  # two stamps end as one


@pytest.mark.parametrize("case", VERDICT_CASES, ids=lambda case: f"{case.group.name}:{case.name}")
async def test_stamps_change_no_answer_in_the_conformance_set(
    keto_module: tuple[str, str], case: VerdictCase,
) -> None:
    """Even stamps naming the identities asked about, or *anyone*, confer nothing."""
    held = expand(case.listings, case.registry).statements | set(case.statements)
    async with _stores(keto_module) as (store, _):
        assert (await store.rebuild(case.registry, held)).status is OutcomeStatus.COMPLETE
        written, = await _stamps(store)
        planted = [dataclasses.replace(written, subject_id=subject)
                   for subject in ("identity:id-a", "identity:id-b", ANYONE_SUBJECT_ID)]
        assert (await store._client.patch_tuples(inserts=planted)).status is (
            OutcomeStatus.COMPLETE)
        assert len(await _stamps(store)) == 1 + len(planted)
        answer = await store.ask([case.question], case.registry)
    assert [a.verdict for a in answer] == _verdicts([case.question], (case.registry, held))
