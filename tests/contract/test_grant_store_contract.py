"""Contract suite for `GrantStore`: `FakeGrantStore` and real Keto v26.2.0 must agree on every
conformance case, batch chunking, atomic rebuild, foreign cleanup and fail-closed errors."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    Statement,
    derived_from,
    evaluate,
    expand,
)
from nora.domain.access_contract import (
    Verdict as ContractVerdict,
)
from nora.domain.managed import OutcomeStatus, Verdict
from nora.domain.resource_registry import INSTANCE
from nora.infra.ory.keto import DEFAULT_MAX_BATCH_CHECK_SIZE, KetoClient, RelationTuple
from nora.people import GrantStore
from nora.people.adapters import keto_grant_store
from nora.people.adapters.keto_grant_store import ANYONE_SUBJECT_ID, KetoGrantStore
from nora.testing.access_conformance import (
    ID_A,
    ID_B,
    NOWHERE,
    R2,
    REFUSAL_CASES,
    RU,
    TREE,
    VERDICT_CASES,
    R,
    RefusalCase,
    RegistryDescription,
    S,
    U,
    VerdictCase,
    allow,
    ask,
    deny,
    direct_room,
)
from nora.testing.grant_store import FakeGrantStore
from tests.integration.managed_ory import keto_module as keto_module


class _CountingKetoClient(KetoClient):
    """Counts the writes and the checks asked for; the session's trace counts the real requests."""

    def __init__(self, *args: Any, counts: dict[str, int], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        object.__setattr__(self, "_counts", counts)

    async def patch_tuples(self, *, inserts=(), deletes=()):
        if inserts or deletes:
            self._counts["patch"] += 1
        return await super().patch_tuples(inserts=inserts, deletes=deletes)

    async def batch_check(self, tuples):
        self._counts["checks"] += len(tuples)
        return await super().batch_check(tuples)


@dataclass
class _Harness:
    kind: str
    store: GrantStore
    fake: FakeGrantStore | None = None
    client: KetoClient | None = None
    counts: dict[str, int] | None = None

    def writes(self) -> int:
        if self.fake is not None:
            return self.fake.write_count
        assert self.counts is not None
        return self.counts["patch"]


@pytest.fixture(params=["fake", "keto"])
async def harness(request: pytest.FixtureRequest) -> AsyncIterator[_Harness]:
    if request.param == "fake":
        fake = FakeGrantStore()
        yield _Harness(kind="fake", store=fake, fake=fake)
        return
    read_url, write_url = request.getfixturevalue("keto_module")
    counts = {"patch": 0, "checks": 0, "batch_posts": 0}

    async def on_start(_session: Any, _context: Any, params: aiohttp.TraceRequestStartParams):
        counts["batch_posts"] += params.url.path == "/relation-tuples/batch/check"

    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(on_start)
    async with aiohttp.ClientSession(trace_configs=[trace]) as session:
        client = _CountingKetoClient(
            session=session, read_url=read_url, write_url=write_url, counts=counts
        )
        yield _Harness(kind="keto", store=KetoGrantStore(client), client=client, counts=counts)


def _expected_verdict(verdict: ContractVerdict) -> Verdict:
    return Verdict.ALLOWED if verdict is ContractVerdict.ALLOWED else Verdict.DENIED


def _case_id(case: VerdictCase | RefusalCase) -> str:
    return f"{case.group.name}:{case.name}"


def _retiring(registry: RegistryDescription, *retired: ResourceAddress) -> RegistryDescription:
    return RegistryDescription(
        tuple(
            RegisteredResource(r.address, r.parent, r.address in retired)
            for r in registry.resources
        ),
        registry.primary,
    )


@pytest.mark.parametrize("case", VERDICT_CASES, ids=_case_id)
async def test_verdict_conformance_cases_match_the_access_contract(
    harness: _Harness, case: VerdictCase
) -> None:
    held = expand(case.listings, case.registry).statements | set(case.statements)
    outcome = await harness.store.rebuild(case.registry, held)
    assert outcome.status is OutcomeStatus.COMPLETE, outcome
    answers = await harness.store.ask([case.question], case.registry)
    assert len(answers) == 1
    assert answers[0].verdict is _expected_verdict(case.expected)


@pytest.mark.parametrize("case", REFUSAL_CASES, ids=_case_id)
async def test_refusal_conformance_cases_refuse_before_writing(
    harness: _Harness, case: RefusalCase
) -> None:
    baseline = (allow(ID_A, Action.SPEAK, R),)
    assert (await harness.store.rebuild(TREE, baseline)).status is OutcomeStatus.COMPLETE
    writes_before = harness.writes()

    outcome = await harness.store.rebuild(case.registry, (*baseline, case.statement))
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == case.expected.value
    if isinstance(case.statement.subject, Identity):
        assert case.statement.subject.id not in outcome.detail
    assert harness.writes() == writes_before
    # Prior state stays intact because the refused rebuild wrote nothing.
    answers = await harness.store.ask([ask(ID_A, Action.SPEAK, R)], TREE)
    assert answers[0].verdict is Verdict.ALLOWED


async def test_suspended_retired_and_anyone_identity_name_follow_contract(
    harness: _Harness,
) -> None:
    literal_anyone = Identity("anyone")
    held = (
        allow(ID_A, Action.SPEAK, INSTANCE),
        allow(ANYONE, Action.SPEAK, INSTANCE),
        allow(ID_A, Action.DIRECT, U),
        allow(literal_anyone, Action.VIEW, R),
    )
    assert (await harness.store.rebuild(TREE, held)).status is OutcomeStatus.COMPLETE
    answers = await harness.store.ask(
        [
            Question(ID_A, True, Action.SPEAK, R),
            Question(ID_A, True, Action.DIRECT, U),
            Question(ID_A, True, Action.SPEAK, direct_room(ID_A)),
            ask(literal_anyone, Action.VIEW, R),
            ask(ID_B, Action.VIEW, R),
            ask(None, Action.VIEW, R),
        ],
        TREE,
    )
    assert [a.verdict for a in answers] == [
        Verdict.DENIED,
        Verdict.DENIED,
        Verdict.DENIED,
        Verdict.ALLOWED,
        Verdict.DENIED,
        Verdict.DENIED,
    ]

    # Retired space: statements on it are not published; allows of the instance still traverse it.
    retired_space = _retiring(TREE, S)
    ret_stmts = (allow(ID_A, Action.SPEAK, INSTANCE), deny(ID_A, Action.SPEAK, S))
    assert (await harness.store.rebuild(retired_space, ret_stmts)).status is OutcomeStatus.COMPLETE
    assert (await harness.store.ask([ask(ID_A, Action.SPEAK, R)], retired_space))[0].verdict is (
        Verdict.ALLOWED
    )

    # Retired instance deny of direct is not published; retired room & primary unit deny locally.
    retired_ws = _retiring(TREE, INSTANCE)
    direct_stmts = (allow(ID_A, Action.DIRECT, U), deny(ID_A, Action.DIRECT, INSTANCE))
    assert (await harness.store.rebuild(retired_ws, direct_stmts)).status is OutcomeStatus.COMPLETE
    assert (await harness.store.ask([ask(ID_A, Action.DIRECT, U)], retired_ws))[0].verdict is (
        Verdict.ALLOWED
    )
    assert (await harness.store.ask([ask(ID_A, Action.SPEAK, R)], _retiring(TREE, R)))[
        0
    ].verdict is Verdict.DENIED
    assert (
        await harness.store.ask([ask(ID_A, Action.SPEAK, direct_room(ID_A))], _retiring(TREE, U))
    )[0].verdict is Verdict.DENIED


async def test_mixed_questions_exceeding_one_batch_answered_in_order(
    harness: _Harness,
) -> None:
    # 130 distinct identities asking speak/view in R produce >256 Keto checks (130 * 2 + 1 = 261),
    # forcing more than one POST /relation-tuples/batch/check against the real 256 batch limit.
    people = [Identity(f"batch-person-{i}") for i in range(130)]
    held: list[Statement] = [
        allow(ANYONE, Action.SPEAK, S),
        allow(ID_A, Action.DIRECT, U),
        allow(ID_A, Action.MANAGE_GRANTS, INSTANCE),
        deny(ID_B, Action.SPEAK, R),
        *(allow(person, Action.VIEW, R) for person in people[::2]),
        *(deny(person, Action.SPEAK, R) for person in people[::3]),
    ]
    assert (await harness.store.rebuild(TREE, held)).status is OutcomeStatus.COMPLETE
    questions: list[Question] = [
        Question(ID_A, True, Action.SPEAK, R),
        ask(ID_A, Action.SPEAK, NOWHERE),
        ask(None, Action.SPEAK, R),
        ask(ID_A, Action.SPEAK, direct_room(ID_A)),
        ask(ID_B, Action.SPEAK, direct_room(ID_A)),
        ask(ID_A, Action.MANAGE_GRANTS, R2),
        ask(ID_B, Action.SPEAK, R),
        *(ask(person, Action.SPEAK if i % 2 == 0 else Action.VIEW, R)
          for i, person in enumerate(people)),
        *(ask(person, Action.VIEW if i % 2 == 0 else Action.SPEAK, R)
          for i, person in enumerate(people)),
    ]
    answers = await harness.store.ask(questions, TREE)
    expected = [_expected_verdict(evaluate(q, held, TREE)) for q in questions]
    assert [a.verdict for a in answers] == expected
    if harness.counts is not None:
        assert DEFAULT_MAX_BATCH_CHECK_SIZE == 256
        assert harness.counts["checks"] > DEFAULT_MAX_BATCH_CHECK_SIZE
        assert harness.counts["batch_posts"] == math.ceil(
            harness.counts["checks"] / DEFAULT_MAX_BATCH_CHECK_SIZE
        )


async def test_rebuild_from_empty_changed_repeated_foreign_and_multi_source(
    harness: _Harness,
) -> None:
    # Start from empty.
    empty = RegistryDescription((RegisteredResource(INSTANCE, None),), None)
    assert (await harness.store.rebuild(empty, ())).status is OutcomeStatus.COMPLETE
    writes_after_empty = harness.writes()

    # From empty to populated (including duplicate sources collapsing to one tuple).
    first = (
        allow(ID_A, Action.SPEAK, S),
        Statement(ID_A, Action.SPEAK, S, Effect.ALLOW, derived_from("discord:g1")),
    )
    assert (await harness.store.rebuild(TREE, first)).status is OutcomeStatus.COMPLETE
    assert harness.writes() == writes_after_empty + 1
    assert (await harness.store.ask([ask(ID_A, Action.SPEAK, R)], TREE))[0].verdict is (
        Verdict.ALLOWED
    )

    # Repeated rebuild writes nothing.
    writes_before_repeat = harness.writes()
    assert (await harness.store.rebuild(TREE, first)).status is OutcomeStatus.COMPLETE
    assert harness.writes() == writes_before_repeat

    # Changed statements replace old ones.
    changed = (allow(ID_B, Action.VIEW, RU),)
    assert (await harness.store.rebuild(TREE, changed)).status is OutcomeStatus.COMPLETE
    assert harness.writes() == writes_before_repeat + 1
    answers = await harness.store.ask(
        [ask(ID_A, Action.SPEAK, R), ask(ID_B, Action.VIEW, RU)], TREE
    )
    assert [a.verdict for a in answers] == [Verdict.DENIED, Verdict.ALLOWED]

    # Foreign tuples are removed on rebuild.
    if harness.fake is not None:
        harness.fake.foreign_present = True
    else:
        assert harness.client is not None
        foreign_direct = RelationTuple(
            "Room", "foreign-room", "grant_speak", subject_id="identity:stranger"
        )
        foreign_userset = RelationTuple(
            "Room",
            "r",
            "grant_speak",
            subject_set=("Unit", "u"),
            subject_set_relation="grant_speak",
        )
        assert (
            await harness.client.patch_tuples(inserts=[foreign_direct, foreign_userset])
        ).status is OutcomeStatus.COMPLETE
    writes_before_clean = harness.writes()
    assert (await harness.store.rebuild(TREE, changed)).status is OutcomeStatus.COMPLETE
    assert harness.writes() == writes_before_clean + 1
    if harness.client is not None:
        stored = await harness.client.all_tuples()
        assert isinstance(stored, frozenset)
        assert not any(t.object == "foreign-room" or t.subject_set_relation for t in stored)


async def test_a_tuple_stored_twice_goes_with_its_statement(keto_module: tuple[str, str]) -> None:
    read_url, write_url = keto_module
    async with aiohttp.ClientSession() as session:
        client = KetoClient(session=session, read_url=read_url, write_url=write_url)
        store = KetoGrantStore(client)
        assert (await store.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        twice = RelationTuple("Room", "r", "grant_speak", subject_id="identity:id-a")
        for _ in range(2):
            assert (await client.patch_tuples(inserts=[twice])).status is OutcomeStatus.COMPLETE
        assert (await store.ask([ask(ID_A, Action.SPEAK, R)], TREE))[0].allowed
        assert (await store.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        assert not (await store.ask([ask(ID_A, Action.SPEAK, R)], TREE))[0].allowed


async def test_an_answer_never_mixes_the_grants_before_and_after_a_write(
    keto_module: tuple[str, str],
) -> None:
    """Both versions deny; the old *anyone* allow beside the new missing deny would allow."""
    read_url, write_url = keto_module

    class _PausedClient(KetoClient):
        async def batch_check(self, tuples):
            answers = list(await super().batch_check(tuples[:-1]))
            if not between.is_set():
                between.set()
                await written.wait()
            return (*answers, *await super().batch_check(tuples[-1:]))

    between, written = asyncio.Event(), asyncio.Event()
    async with aiohttp.ClientSession() as session:
        store = KetoGrantStore(
            _PausedClient(session=session, read_url=read_url, write_url=write_url)
        )
        open_room = (allow(ANYONE, Action.SPEAK, R), deny(ID_A, Action.SPEAK, R))
        assert (await store.rebuild(TREE, open_room)).status is OutcomeStatus.COMPLETE
        asking = asyncio.create_task(store.ask([ask(ID_A, Action.SPEAK, R)], TREE))
        await between.wait()
        assert (await store.rebuild(TREE, ())).status is OutcomeStatus.COMPLETE
        written.set()
        assert (await asking)[0].verdict is Verdict.DENIED


async def test_an_answer_waits_for_no_write_in_flight(keto_module: tuple[str, str]) -> None:
    """The write never finishes until the answer is in, so a reader that waits never answers."""
    read_url, write_url = keto_module

    class _SlowPatchClient(KetoClient):
        async def patch_tuples(self, *, inserts=(), deletes=()):
            patching.set()
            await answered.wait()
            return await super().patch_tuples(inserts=inserts, deletes=deletes)

    patching, answered = asyncio.Event(), asyncio.Event()
    async with aiohttp.ClientSession() as session:
        store = KetoGrantStore(
            _SlowPatchClient(session=session, read_url=read_url, write_url=write_url)
        )
        open_room = (allow(ID_A, Action.SPEAK, R),)
        answered.set()
        assert (await store.rebuild(TREE, open_room)).status is OutcomeStatus.COMPLETE
        answered.clear()
        patching.clear()
        writing = asyncio.create_task(store.rebuild(TREE, ()))
        await patching.wait()
        answer = await asyncio.wait_for(store.ask([ask(ID_A, Action.SPEAK, R)], TREE), 5)
        answered.set()
        assert answer[0].verdict is Verdict.UNAVAILABLE
        assert (await writing).status is OutcomeStatus.COMPLETE
        assert (await store.ask([ask(ID_A, Action.SPEAK, R)], TREE))[0].verdict is Verdict.DENIED


async def test_an_answer_that_waited_for_a_write_is_kept_once_it_lands(
    keto_module: tuple[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write is in flight through two tries and lands before the last, which overlaps none."""
    read_url, write_url = keto_module
    patching, released = asyncio.Event(), asyncio.Event()
    pauses, sleep = [0], asyncio.sleep

    class _SlowPatchClient(KetoClient):
        async def patch_tuples(self, *, inserts=(), deletes=()):
            patching.set()
            await released.wait()
            return await super().patch_tuples(inserts=inserts, deletes=deletes)

    async def _paused(delay: float, *args: Any) -> Any:
        if delay != keto_grant_store._ASK_RETRY_PAUSE_SECONDS:
            return await sleep(delay, *args)
        pauses[0] += 1
        if pauses[0] == 2:
            released.set()
            assert (await writing).status is OutcomeStatus.COMPLETE

    async with aiohttp.ClientSession() as session:
        store = KetoGrantStore(
            _SlowPatchClient(session=session, read_url=read_url, write_url=write_url)
        )
        released.set()
        open_room = (allow(ID_A, Action.SPEAK, R),)
        assert (await store.rebuild(TREE, open_room)).status is OutcomeStatus.COMPLETE
        released.clear()
        patching.clear()
        writing = asyncio.create_task(store.rebuild(TREE, ()))
        await patching.wait()
        monkeypatch.setattr(asyncio, "sleep", _paused)
        answer = await asyncio.wait_for(store.ask([ask(ID_A, Action.SPEAK, R)], TREE), 5)
    assert (answer[0].verdict, pauses[0]) == (Verdict.DENIED, 2)


async def test_an_answer_overtaken_by_every_write_is_unavailable(
    keto_module: tuple[str, str],
) -> None:
    """Each check answers from grants a write then replaces; none of those answers is kept."""
    read_url, write_url = keto_module

    class _OvertakenClient(KetoClient):
        async def batch_check(self, tuples):
            answers = await super().batch_check(tuples)
            flips.append(not flips[-1])
            statements = (allow(ID_A, Action.SPEAK, R),) if flips[-1] else ()
            assert (await store.rebuild(TREE, statements)).status is OutcomeStatus.COMPLETE
            return answers

    flips = [True]
    async with aiohttp.ClientSession() as session:
        store = KetoGrantStore(
            _OvertakenClient(session=session, read_url=read_url, write_url=write_url)
        )
        assert (
            await store.rebuild(TREE, (allow(ID_A, Action.SPEAK, R),))
        ).status is OutcomeStatus.COMPLETE
        answer = await asyncio.wait_for(store.ask([ask(ID_A, Action.SPEAK, R)], TREE), 5)
        assert answer[0].verdict is Verdict.UNAVAILABLE


# Two versions of the grants for each kind of write; the question is always id-a's on R.
_BOTH = (allow(ID_A, Action.SPEAK, R), allow(ID_B, Action.SPEAK, R))
_EXTRA_ROOM = ResourceAddress(ResourceKind.GROUP_ROOM, "r-extra")
_WIDER = RegistryDescription((*TREE.resources, RegisteredResource(_EXTRA_ROOM, U)), TREE.primary)
_WRITES: dict[str, tuple[tuple[RegistryDescription, tuple[Statement, ...]], ...]] = {
    "another identity": ((TREE, _BOTH), (TREE, _BOTH[:1])),
    "this identity": ((TREE, _BOTH), (TREE, (*_BOTH, deny(ID_A, Action.SPEAK, R)))),
    "anyone": ((TREE, _BOTH), (TREE, (*_BOTH, allow(ANYONE, Action.SPEAK, R)))),
    "containment": ((TREE, _BOTH), (_WIDER, _BOTH)),
}


@pytest.mark.parametrize(
    "when", ["held in flight", "begun while asked", "begun and ended while asked"])
@pytest.mark.parametrize("write", list(_WRITES))
async def test_a_write_makes_unavailable_only_the_answers_it_reaches(
    keto_module: tuple[str, str], write: str, when: str,
) -> None:
    """Another identity's statement never reaches this identity's answer; this identity's own,
    anyone's, or a containment change reaches it, and it still fails closed."""
    read_url, write_url = keto_module
    versions = _WRITES[write]

    class _Client(KetoClient):
        async def patch_tuples(self, *, inserts=(), deletes=()):
            if holding:
                patching.set()
                await released.wait()
            return await super().patch_tuples(inserts=inserts, deletes=deletes)

        async def batch_check(self, tuples):
            answers = await super().batch_check(tuples)
            if beginning and not writes:  # nothing has landed when the answer is in
                writes.append(asyncio.create_task(store.rebuild(*versions[1])))
                await patching.wait()
            if overtaking:  # every try is overtaken by a whole write of the other version
                flips.append(not flips[-1])
                registry, statements = versions[1 if flips[-1] else 0]
                assert (await store.rebuild(registry, statements)).status is (
                    OutcomeStatus.COMPLETE)
            return answers

    holding = beginning = overtaking = False
    flips, writes = [False], list[asyncio.Task[Any]]()
    patching, released = asyncio.Event(), asyncio.Event()
    async with aiohttp.ClientSession() as session:
        store = KetoGrantStore(_Client(session=session, read_url=read_url, write_url=write_url))
        assert (await store.rebuild(*versions[0])).status is OutcomeStatus.COMPLETE
        question = [ask(ID_A, Action.SPEAK, R)]
        if when != "begun and ended while asked":
            holding, beginning = True, when == "begun while asked"
            if not beginning:
                writes.append(asyncio.create_task(store.rebuild(*versions[1])))
                await patching.wait()
            answer = await asyncio.wait_for(store.ask(question, TREE), 5)
            released.set()
            assert (await writes[0]).status is OutcomeStatus.COMPLETE
        else:
            overtaking = True
            answer = await asyncio.wait_for(store.ask(question, TREE), 5)
            overtaking = False
    if write == "another identity":
        assert answer[0].verdict is Verdict.ALLOWED  # available, and right in both versions
    else:
        assert answer[0].verdict is Verdict.UNAVAILABLE


# Entries Nora never wrote: a stray id, whoever may speak in another room, and `anyone` on
# relations it cannot be asked about.
_STRAY: dict[str, RelationTuple] = {
    "id": RelationTuple("Room", "r", "grant_speak", subject_id="legacy-external"),
    "set": RelationTuple("Room", "r", "grant_speak", subject_set=("Room", "r-extra"),
                         subject_set_relation="grant_speak"),
    "anyone manages": RelationTuple("Room", "r", "grant_manage_grants",
                                    subject_id=ANYONE_SUBJECT_ID),
    "anyone barred from managing": RelationTuple("Room", "r", "deny_manage_members",
                                                 subject_id=ANYONE_SUBJECT_ID),
    "anyone direct": RelationTuple("Unit", "u", "grant_direct", subject_id=ANYONE_SUBJECT_ID),
    "anyone on an unknown relation": RelationTuple("Room", "r", "legacy",
                                                   subject_id=ANYONE_SUBJECT_ID),
}


async def _while_cleared(
    keto_module: tuple[str, str], stray: RelationTuple,
) -> tuple[list[Verdict], list[Verdict]]:
    """id-a and id-b asked about R while Nora clears `stray`, and again once she has."""
    read_url, write_url = keto_module
    patching, released = asyncio.Event(), asyncio.Event()

    class _Holding(KetoClient):
        async def patch_tuples(self, *, inserts=(), deletes=()):
            patching.set()
            await released.wait()
            return await super().patch_tuples(inserts=inserts, deletes=deletes)

    statements = (allow(ID_A, Action.SPEAK, R), allow(ID_B, Action.SPEAK, _EXTRA_ROOM))
    asked = [ask(ID_A, Action.SPEAK, R), ask(ID_B, Action.SPEAK, R)]
    async with aiohttp.ClientSession() as session:
        client = KetoClient(session=session, read_url=read_url, write_url=write_url)
        assert (await KetoGrantStore(client).rebuild(_WIDER, statements)
                ).status is OutcomeStatus.COMPLETE
        assert (await client.patch_tuples(inserts=[stray])).status is OutcomeStatus.COMPLETE
        store = KetoGrantStore(_Holding(session=session, read_url=read_url, write_url=write_url))
        clearing = asyncio.create_task(store.rebuild(_WIDER, statements))
        await asyncio.wait_for(patching.wait(), 5)
        during = await asyncio.wait_for(store.ask(asked, _WIDER), 5)
        released.set()
        assert (await clearing).status is OutcomeStatus.COMPLETE
        after = await store.ask(asked, _WIDER)
    return [a.verdict for a in during], [a.verdict for a in after]


@pytest.mark.parametrize("stray", list(_STRAY))
async def test_clearing_an_entry_nora_never_wrote_leaves_other_answers_available(
    keto_module: tuple[str, str], stray: str,
) -> None:
    # The stray set names id-b, and still lets nobody speak in R.
    settled = [Verdict.ALLOWED, Verdict.DENIED]
    assert await _while_cleared(keto_module, _STRAY[stray]) == (settled, settled)


@pytest.mark.parametrize("relation", ["grant_speak", "deny_speak", "grant_view", "deny_view"])
async def test_clearing_an_entry_that_reaches_everyone_leaves_no_answer_until_it_is_whole(
    keto_module: tuple[str, str], relation: str,
) -> None:
    planted = RelationTuple("Room", "r", relation, subject_id=ANYONE_SUBJECT_ID)
    during, after = await _while_cleared(keto_module, planted)
    assert during == [Verdict.UNAVAILABLE] * 2 and after == [Verdict.ALLOWED, Verdict.DENIED]


async def test_keto_patch_applies_as_one_transaction(keto_module: tuple[str, str]) -> None:
    read_url, write_url = keto_module
    async with aiohttp.ClientSession() as session:
        client = KetoClient(session=session, read_url=read_url, write_url=write_url)
        store = KetoGrantStore(client)
        baseline = (allow(ID_A, Action.SPEAK, R),)
        assert (await store.rebuild(TREE, baseline)).status is OutcomeStatus.COMPLETE
        before = await client.all_tuples()
        assert isinstance(before, frozenset)

        # Combine a valid delete of an existing tuple, a valid insert, and a delta targeting
        # an undeclared namespace (which fails mapping inside Keto's SQL transaction).
        existing_grant = RelationTuple("Room", "r", "grant_speak", subject_id="identity:id-a")
        assert existing_grant in before
        new_grant = RelationTuple("Room", "r", "grant_view", subject_id="identity:id-b")
        invalid_ns = RelationTuple("UndeclaredNamespace", "x", "grant_speak", subject_id="id")
        outcome = await client.patch_tuples(
            inserts=(new_grant, invalid_ns), deletes=(existing_grant,)
        )
        assert outcome.status is OutcomeStatus.UNAVAILABLE
        after = await client.all_tuples()
        assert after == before


async def _run_with_stub(
    handler: Callable[[web.Request], Any],
) -> AsyncIterator[tuple[KetoGrantStore, KetoClient]]:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as session:
            client = KetoClient(session=session, read_url=base, write_url=base)
            yield KetoGrantStore(client), client
    finally:
        await runner.cleanup()


async def test_batch_item_error_missing_extra_malformed_and_readback_mismatch() -> None:
    mode = {"kind": "item_error"}

    async def handler(request: web.Request) -> web.StreamResponse:
        if request.path == "/relation-tuples/batch/check":
            kind = mode["kind"]
            if kind == "item_error":
                # First question (ID_A manage_grants) errors; second (ID_B manage_grants) succeeds.
                return web.json_response(
                    {
                        "results": [
                            {"allowed": False, "error": "secret-internal-detail"},
                            {"allowed": True},
                        ]
                    }
                )
            if kind == "missing_item":
                return web.json_response({"results": [{"allowed": True}]})
            if kind == "extra_item":
                return web.json_response(
                    {"results": [{"allowed": True}, {"allowed": False}, {"allowed": False}]}
                )
            if kind == "malformed_json":
                return web.Response(status=200, text="not-json", content_type="application/json")
            if kind == "malformed_shape":
                return web.json_response({"results": "not-a-list"})
            if kind == "non_bool_allowed":
                return web.json_response({"results": [{"allowed": "yes"}, {"allowed": True}]})
            if kind == "redirect":
                return web.Response(status=302, headers={"Location": "http://127.0.0.1/elsewhere"})
        if request.path == "/relation-tuples" and request.method == "GET":
            if mode["kind"] == "readback_fails" and mode["patched"]:
                return web.Response(status=503)
            # Always returns empty so read-back after PATCH disagrees with desired state.
            return web.json_response({"relation_tuples": [], "next_page_token": ""})
        if request.path == "/admin/relation-tuples" and request.method == "PATCH":
            mode["patched"] = "yes"
            return web.Response(status=503 if mode["kind"] == "patch_fails" else 204)
        return web.Response(status=500)

    pair = [ask(ID_A, Action.MANAGE_GRANTS, R), ask(ID_B, Action.MANAGE_GRANTS, R)]
    async for store, _ in _run_with_stub(handler):
        mode["kind"] = "item_error"
        res = await store.ask(pair, TREE)
        assert res[0].verdict is Verdict.UNAVAILABLE
        assert "secret-internal-detail" not in res[0].detail
        assert res[1].verdict is Verdict.ALLOWED

        for fault in (
            "missing_item",
            "extra_item",
            "malformed_json",
            "malformed_shape",
            "redirect",
        ):
            mode["kind"] = fault
            res = await store.ask(pair, TREE)
            assert [r.verdict for r in res] == [Verdict.UNAVAILABLE, Verdict.UNAVAILABLE], fault

        mode["kind"] = "non_bool_allowed"
        res = await store.ask(pair, TREE)
        assert res[0].verdict is Verdict.UNAVAILABLE
        assert res[1].verdict is Verdict.ALLOWED

        # Read-back disagrees after a 204 PATCH -> incomplete.
        outcome = await store.rebuild(TREE, (allow(ID_A, Action.SPEAK, R),))
        assert outcome.status is OutcomeStatus.INCOMPLETE

        # Once the write was sent, a failure is never reported as nothing done.
        for fault in ("patch_fails", "readback_fails"):
            mode.update(kind=fault, patched="")
            outcome = await store.rebuild(TREE, (allow(ID_A, Action.SPEAK, R),))
            assert outcome.status is OutcomeStatus.INCOMPLETE, fault


@pytest.mark.parametrize("kind", ["fake", "keto"])
async def test_store_down_is_unavailable_for_ask_and_rebuild(kind: str) -> None:
    question = ask(ID_A, Action.SPEAK, R)
    if kind == "fake":
        store: GrantStore = FakeGrantStore()
        assert isinstance(store, FakeGrantStore)
        store.down = True
        assert (await store.ask([question], TREE))[0].verdict is Verdict.UNAVAILABLE
        assert (await store.rebuild(TREE, (allow(ID_A, Action.SPEAK, R),))).status is (
            OutcomeStatus.UNAVAILABLE
        )
        return
    async with aiohttp.ClientSession() as session:
        client = KetoClient(
            session=session,
            read_url="http://127.0.0.1:1",
            write_url="http://127.0.0.1:1",
            timeout_seconds=1.0,
        )
        store = KetoGrantStore(client)
        assert (await store.ask([question], TREE))[0].verdict is Verdict.UNAVAILABLE
        assert (await store.rebuild(TREE, (allow(ID_A, Action.SPEAK, R),))).status is (
            OutcomeStatus.UNAVAILABLE
        )
