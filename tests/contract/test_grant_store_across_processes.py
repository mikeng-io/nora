"""Two `KetoGrantStore`s, each with its own client and session, on one real Keto: the asker never
sees the writer's in-process counters, so only what it reads from Keto keeps its answers whole."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, ClassVar

import aiohttp
import pytest
from aiohttp import web

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Identity,
    Question,
    RegisteredResource,
    Statement,
    evaluate,
    expand,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import OutcomeStatus, Verdict, allowed, check_unavailable
from nora.infra.ory.keto import KetoClient, RelationTuple
from nora.people.adapters.keto_grant_store import (
    ANYONE_SUBJECT_ID,
    KetoGrantStore,
    _desired_tuples,
    is_stamp,
)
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
    """Bob's grant changes after every round; id-a's answer is kept from the first."""
    flips, reads = [True], [0]
    both = (allow(ID_A, Action.SPEAK, R), allow(ID_B, Action.SPEAK, R))

    class _BobChanging(KetoClient):
        async def all_tuples(self, **match):
            reads[0] += bool(match)
            return await super().all_tuples(**match)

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
    assert (len(flips) - 1, reads[0]) == (1, 2)  # rounds asked, stamp reads


async def test_two_publishes_inside_one_round_cost_one_more_and_still_answer(
    keto_module: tuple[str, str],
) -> None:
    """The first reaches id-a between the checks; the second, bob's, lands after them and
    replaced the first, not the stamp id-a read before."""
    old, new = _MIXED["anyone and a deny withdrawn"]
    bob = allow(ID_B, Action.SPEAK, R)
    rounds = [0]

    class _TwoPublishes(KetoClient):
        async def batch_check(self, tuples):
            rounds[0] += 1
            if rounds[0] > 1:
                return await super().batch_check(tuples)
            head = await super().batch_check(tuples[:-1])
            assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
            tail = await super().batch_check(tuples[-1:])
            assert (await writer.rebuild(new[0], (*new[1], bob))).status is (
                OutcomeStatus.COMPLETE)
            return (*head, *tail)

    async with _stores(keto_module, _TwoPublishes) as (asker, writer):
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        answer = await asyncio.wait_for(asker.ask(_SPEAK, TREE), 5)
    assert [a.verdict for a in answer] == [Verdict.DENIED]
    assert rounds == [2]


@pytest.mark.parametrize("subject", ["everyone", "x:y:everyone", "none:none:subject:identity:id-a"])
async def test_a_subject_whose_id_spells_a_stamp_key_reaches_only_itself(
    keto_module: tuple[str, str], subject: str,
) -> None:
    """An entry Nora never wrote, for a subject id that spells another key or carries the
    stamp's separator, is cleared after every round."""
    rounds = [0]
    stray = RelationTuple("Room", "r", "grant_speak", subject_id=subject)

    class _Clearing(KetoClient):
        async def batch_check(self, tuples):
            answers = await super().batch_check(tuples)
            rounds[0] += 1
            assert (await self.patch_tuples(inserts=[stray])).status is OutcomeStatus.COMPLETE
            assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
            return answers

    async with _stores(keto_module, _Clearing) as (asker, writer):
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        answer = await asyncio.wait_for(asker.ask(_SPEAK, TREE), 5)
    assert [a.verdict for a in answer] == [Verdict.ALLOWED]
    assert rounds == [1]


async def test_a_stamp_absent_before_and_present_after_has_moved(
    keto_module: tuple[str, str],
) -> None:
    """A store an older Nora left without stamps; this one moves a room, writing everyone's."""
    old, new = _MIXED["a room moved to another parent"]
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
        assert (await writer._client.patch_tuples(deletes=tuple(await _stamps(writer)))
                ).status is OutcomeStatus.COMPLETE
        asking = asyncio.create_task(asker.ask(_SPEAK, TREE))
        await between.wait()
        assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
        written.set()
        answer = await asyncio.wait_for(asking, 5)
    assert [a.verdict for a in answer] == [Verdict.DENIED]


_FAULTS: dict[str, tuple[dict[str, Any], list[Verdict]]] = {
    "item error": (
        {"results": [{"allowed": False, "error": "x"}, {"allowed": True}]},
        [Verdict.UNAVAILABLE, Verdict.ALLOWED],
    ),
    "malformed body": ({"results": "not-a-list"}, [Verdict.UNAVAILABLE, Verdict.UNAVAILABLE]),
}
_PAIR = [ask(ID_A, Action.MANAGE_GRANTS, R), ask(ID_B, Action.MANAGE_GRANTS, R)]


def _stamped() -> web.Response:
    """A stamp read that finds the same stamp every time."""
    row = {"namespace": "Identity", "object": "grants", "relation": "stamp",
           "subject_id": "held:none:everyone"}
    return web.json_response({"relation_tuples": [row], "next_page_token": ""})


@pytest.mark.parametrize("fault", list(_FAULTS))
async def test_an_unavailable_check_in_the_kept_round_is_unavailable(fault: str) -> None:
    body, expected = _FAULTS[fault]

    async def handler(request: web.Request) -> web.StreamResponse:
        if request.path == "/relation-tuples":
            return web.json_response({"relation_tuples": [], "next_page_token": ""})
        return web.json_response(body)

    async for store, _ in _run_with_stub(handler):
        assert [a.verdict for a in await store.ask(_PAIR, TREE)] == expected


@pytest.mark.parametrize("unreadable", ["before the checks", "after them"])
async def test_an_unreadable_stamp_is_unavailable(unreadable: str) -> None:
    """The stamps hold, but one read of them fails."""
    checks = [0]

    async def handler(request: web.Request) -> web.StreamResponse:
        if request.path == "/relation-tuples":
            failing = checks[0] == (0 if unreadable == "before the checks" else 1)
            return web.Response(status=503) if failing else _stamped()
        checks[0] += 1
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


def _parts(stamps: frozenset[RelationTuple]) -> tuple[set[str], set[str], set[str]]:
    """The values, replaced values and keys of a stamp's entries."""
    fields = [row.subject_id.split(":", 2) for row in stamps if row.subject_id]
    return ({f[0] for f in fields}, {f[1] for f in fields}, {f[2] for f in fields})


async def test_a_publish_replaces_the_whole_stamp_naming_whom_it_reached(
    keto_module: tuple[str, str],
) -> None:
    both = (*_SPEAK_GRANT, allow(ID_B, Action.SPEAK, R))
    async with _stores(keto_module) as (store, _):
        assert (await store.rebuild(_MOVED, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        assert (await store.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        first = await _stamps(store)
        (value,), _, keys = _parts(first)
        assert keys == {"everyone"}  # containment reaches everyone
        assert (await store.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        assert await _stamps(store) == first  # nothing to change, nothing written
        assert (await store.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        second = await _stamps(store)
        assert _parts(second)[1:] == ({value}, {"subject:identity:id-b"})
        extra = dataclasses.replace(next(iter(second)), subject_id="other:none:everyone")
        assert (await store._client.patch_tuples(inserts=[extra])).status is (
            OutcomeStatus.COMPLETE)
        assert (await store.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        third = await _stamps(store)  # two stamps end as one, though nothing else changed
        assert len(_parts(third)[0]) == 1 and not third & (second | {extra})
        crowd = [allow(Identity(f"crowd-{i}"), Action.VIEW, R) for i in range(51)]
        assert (await store.rebuild(TREE, (*both, *crowd[:50]))).status is (
            OutcomeStatus.COMPLETE)
        assert len(_parts(await _stamps(store))[2]) == 50
        assert (await store.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        assert (await store.rebuild(TREE, (*both, *crowd))).status is OutcomeStatus.COMPLETE
        assert _parts(await _stamps(store))[2] == {"everyone"}  # more than 50: everyone


async def test_a_publish_that_finds_no_stamp_says_it_replaced_none(
    keto_module: tuple[str, str],
) -> None:
    async with _stores(keto_module) as (store, _):
        assert (await store.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        assert (await store._client.patch_tuples(deletes=tuple(await _stamps(store)))
                ).status is OutcomeStatus.COMPLETE
        assert (await store.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        assert _parts(await _stamps(store))[1:] == ({"none"}, {"subject:identity:id-a"})


async def _publish_as_older(store: KetoGrantStore, version: _Version) -> None:
    """What a version that knows no stamp publishes: the difference, the stamp gone as foreign."""
    held = await store._client.all_tuples()
    assert isinstance(held, frozenset)
    desired = _desired_tuples(*version)
    applied = await store._client.patch_tuples(
        inserts=tuple(desired - held), deletes=tuple(held - desired))
    assert applied.status is OutcomeStatus.COMPLETE
    assert await store._client.all_tuples() == desired


@pytest.mark.parametrize("change", list(_MIXED))
async def test_after_a_rollback_and_a_new_start_no_answer_opens(
    keto_module: tuple[str, str], change: str,
) -> None:
    """Newer, then older, then newer again: each start holds new stores on the same Keto."""
    old, new = _MIXED[change]
    allowing = (TREE, _SPEAK_GRANT)
    async with _stores(keto_module) as (first, _):
        assert (await first.rebuild(*allowing)).status is OutcomeStatus.COMPLETE
        assert await _stamps(first)
        assert [a.verdict for a in await first.ask(_SPEAK, TREE)] == [Verdict.ALLOWED]
        await _publish_as_older(first, old)

    between, written = asyncio.Event(), asyncio.Event()
    pausing = False

    class _PausedBeforeLast(KetoClient):
        async def batch_check(self, tuples):
            if not pausing or between.is_set():
                return await super().batch_check(tuples)
            head = await super().batch_check(tuples[:-1])
            between.set()
            await written.wait()
            return (*head, *await super().batch_check(tuples[-1:]))

    async with _stores(keto_module, _PausedBeforeLast) as (asker, writer):
        # The older one's rights hold, and its withdrawal of what the newer one granted.
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.DENIED]
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        assert await _stamps(writer) == frozenset()  # nothing to change, so still no stamp
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.DENIED]
        pausing = True
        asking = asyncio.create_task(asker.ask(_SPEAK, TREE))
        await between.wait()
        assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
        written.set()
        answer = await asyncio.wait_for(asking, 5)
        assert [a.verdict for a in answer] == [Verdict.DENIED]
        assert _parts(await _stamps(writer))[1] == {"none"}


async def test_a_stamp_an_older_version_clears_inside_a_round_hides_no_write(
    keto_module: tuple[str, str],
) -> None:
    """No stamp at first: one publish reaches id-a, an older version clears its stamp, and the
    next, bob's, says it replaced none, as if nothing had happened between."""
    old, new = _MIXED["anyone and a deny withdrawn"]
    bob = allow(ID_B, Action.SPEAK, R)
    rounds = [0]

    class _ThreePublishes(KetoClient):
        async def batch_check(self, tuples):
            rounds[0] += 1
            if rounds[0] > 1:
                return await super().batch_check(tuples)
            head = await super().batch_check(tuples[:-1])
            assert (await writer.rebuild(*new)).status is OutcomeStatus.COMPLETE
            await _publish_as_older(writer, new)
            tail = await super().batch_check(tuples[-1:])
            assert (await writer.rebuild(new[0], (*new[1], bob))).status is (
                OutcomeStatus.COMPLETE)
            return (*head, *tail)

    async with _stores(keto_module, _ThreePublishes) as (asker, writer):
        assert (await writer.rebuild(*old)).status is OutcomeStatus.COMPLETE
        await _publish_as_older(writer, old)
        answer = await asyncio.wait_for(asker.ask(_SPEAK, TREE), 5)
    assert [a.verdict for a in answer] == [Verdict.DENIED]
    assert rounds == [2]


@pytest.mark.parametrize("case", VERDICT_CASES, ids=lambda case: f"{case.group.name}:{case.name}")
async def test_stamps_change_no_answer_in_the_conformance_set(
    keto_module: tuple[str, str], case: VerdictCase,
) -> None:
    """Even stamps on every resource's key, naming the identities asked about or *anyone*,
    confer nothing."""
    held = expand(case.listings, case.registry).statements | set(case.statements)
    async with _stores(keto_module) as (store, _):
        assert (await store.rebuild(case.registry, held)).status is OutcomeStatus.COMPLETE
        written = await _stamps(store)
        planted = {dataclasses.replace(next(iter(written)), object=r.address.key, subject_id=sid)
                   for r in case.registry.resources
                   for sid in ("identity:id-a", "identity:id-b", ANYONE_SUBJECT_ID)} - written
        assert (await store._client.patch_tuples(inserts=tuple(planted))).status is (
            OutcomeStatus.COMPLETE)
        stored = await store._client.all_tuples()
        assert isinstance(stored, frozenset) and planted <= stored
        answer = await store.ask([case.question], case.registry)
    assert [a.verdict for a in answer] == _verdicts([case.question], (case.registry, held))


class _Counted(KetoClient):
    """Counts the checks that reach Keto, and can hold or fail them."""

    asked: ClassVar[list[int]] = []
    begun: ClassVar[asyncio.Event]
    gate: ClassVar[asyncio.Event | None] = None
    failing: ClassVar[bool] = False

    async def batch_check(self, tuples):
        self.asked.append(len(tuples))
        self.begun.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.failing:
            return tuple(check_unavailable("generated outage") for _ in tuples)
        return await super().batch_check(tuples)


@pytest.fixture
def counted(monkeypatch) -> type[_Counted]:
    for name, value in (
        ("asked", []), ("begun", asyncio.Event()), ("gate", None), ("failing", False),
    ):
        monkeypatch.setattr(_Counted, name, value, raising=False)
    return _Counted


async def test_an_answer_is_kept_until_another_process_changes_a_right(
    keto_module: tuple[str, str], counted: type[_Counted],
) -> None:
    async with _stores(keto_module, counted) as (asker, writer):
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        for _ in range(3):
            assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.ALLOWED]
        assert len(counted.asked) == 1
        assert (await writer.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.DENIED]


async def test_a_withdrawal_ends_every_answer_it_reached_not_only_the_one_asked_first(
    keto_module: tuple[str, str], counted: type[_Counted],
) -> None:
    both = (*_SPEAK_GRANT, allow(ID_B, Action.SPEAK, R))
    b_speaks = [ask(ID_B, Action.SPEAK, R)]
    async with _stores(keto_module, counted) as (asker, writer):
        assert (await writer.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        for question in (_SPEAK, b_speaks):
            assert [a.verdict for a in await asker.ask(question, TREE)] == [Verdict.ALLOWED]
        assert (await writer.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        for question in (_SPEAK, b_speaks):
            assert [a.verdict for a in await asker.ask(question, TREE)] == [Verdict.DENIED]


async def test_a_right_everyone_had_ends_for_the_one_who_asked_before(
    keto_module: tuple[str, str],
) -> None:
    async with _stores(keto_module) as (asker, writer):
        everyone = (allow(ANYONE, Action.SPEAK, R),)
        assert (await writer.rebuild(TREE, everyone)).status is OutcomeStatus.COMPLETE
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.ALLOWED]
        assert (await writer.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.DENIED]


async def test_a_withdrawal_counts_though_another_change_followed_it_unseen(
    keto_module: tuple[str, str],
) -> None:
    both = (*_SPEAK_GRANT, allow(ID_B, Action.SPEAK, R))
    questions = (_SPEAK, [ask(ID_B, Action.SPEAK, R)])
    async with _stores(keto_module) as (asker, writer):
        assert (await writer.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        for question in questions:
            assert [a.verdict for a in await asker.ask(question, TREE)] == [Verdict.ALLOWED]
        unrelated = (allow(Identity("id-generated-other"), Action.SPEAK, R),)
        for held in ((), unrelated):
            assert (await writer.rebuild(TREE, held)).status is OutcomeStatus.COMPLETE
        for question in questions:
            assert [a.verdict for a in await asker.ask(question, TREE)] == [Verdict.DENIED]


async def test_a_change_to_somebody_else_leaves_an_answer_kept(
    keto_module: tuple[str, str], counted: type[_Counted],
) -> None:
    async with _stores(keto_module, counted) as (asker, writer):
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        await asker.ask(_SPEAK, TREE)
        both = (*_SPEAK_GRANT, allow(ID_B, Action.SPEAK, R))
        assert (await writer.rebuild(TREE, both)).status is OutcomeStatus.COMPLETE
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.ALLOWED]
        assert len(counted.asked) == 1
        # What was carried over still ends when a later change does reach it.
        assert (await writer.rebuild(TREE, both[1:])).status is OutcomeStatus.COMPLETE
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.DENIED]


async def test_only_what_was_not_answered_yet_is_asked(
    keto_module: tuple[str, str], counted: type[_Counted],
) -> None:
    async with _stores(keto_module, counted) as (asker, writer):
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        await asker.ask(_SPEAK, TREE)
        both = await asker.ask([ask(ID_B, Action.SPEAK, R), *_SPEAK], TREE)
        alone = await asker.ask([ask(ID_B, Action.SPEAK, R)], TREE)
    assert [a.verdict for a in both] == [Verdict.DENIED, Verdict.ALLOWED]
    assert [a.verdict for a in alone] == [Verdict.DENIED]
    # Of the three rows of the second question, the one about anyone was known.
    assert counted.asked == [3, 2]


async def test_those_who_ask_the_same_at_once_share_one_check_and_one_may_leave(
    keto_module: tuple[str, str], counted: type[_Counted],
) -> None:
    counted.gate = asyncio.Event()
    async with _stores(keto_module, counted) as (asker, writer):
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        asking = [asyncio.create_task(asker.ask(_SPEAK, TREE)) for _ in range(5)]
        await counted.begun.wait()
        await asyncio.sleep(0.2)  # the others arrive meanwhile; one that is late finds it kept
        asking[0].cancel()
        counted.gate.set()
        answers = await asyncio.wait_for(asyncio.gather(*asking[1:]), 5)
    assert {a.verdict for answer in answers for a in answer} == {Verdict.ALLOWED}
    assert len(counted.asked) == 1


async def test_a_check_that_failed_is_asked_again(
    keto_module: tuple[str, str], counted: type[_Counted],
) -> None:
    async with _stores(keto_module, counted) as (asker, writer):
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        counted.failing = True
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.UNAVAILABLE]
        counted.failing = False
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.ALLOWED]


async def test_an_edit_made_in_keto_by_hand_counts_within_a_minute(
    keto_module: tuple[str, str],
) -> None:
    now = [0.0]
    async with _stores(keto_module) as (asker, writer):
        asker = KetoGrantStore(asker._client, clock=lambda: now[0])
        assert (await writer.rebuild(TREE, _SPEAK_GRANT)).status is OutcomeStatus.COMPLETE
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.ALLOWED]
        grant = {row for row in _desired_tuples(TREE, _SPEAK_GRANT)
                 if row.relation == "grant_speak"}
        assert (await writer._client.patch_tuples(inserts=(), deletes=tuple(grant))
                ).status is OutcomeStatus.COMPLETE
        now[0] = 60.0
        assert [a.verdict for a in await asker.ask(_SPEAK, TREE)] == [Verdict.DENIED]
