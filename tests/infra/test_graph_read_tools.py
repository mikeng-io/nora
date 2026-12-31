"""Read tools follow the generated graph and its room scope."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
import json
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import MemoryDeps, RuntimeDeps, ToolCollaborators, ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.doctrine.loader import Doctrine
from nora.domain.lineage import RoomFacts
from nora.memory import ActAuthority, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.tools.search import MAX_MEMORY_RESULT_CHARS
from nora.memory.app.act_scope import act_event, pass_shown, resolve_graph_handle
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import Scope
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.obs.metrics import Metrics
from nora.testing import FakeRosterSource
from nora.testing.query_embedder import FakeQueryEmbedder
from nora.testing.room_slots import FakeRoomSlots
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import CLAIM_PROPOSAL, PASS
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers
from tests.infra.test_pass_assembly import _assembler, _called, _floor
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    PERSON,
    READ,
    ROOM,
    UNIT,
    scenario,  # noqa: F401
    write_edge,
)
from tests.test_room_tools import MILES


def specs(
    scenario, *, clock=lambda: NOW, room_id=ROOM, scope=SCOPE, metrics=None,
    graph=True, content_checks=True, embedder=None, model=None,
):
    member_account = "fixture-reader-account"
    people = replace(scenario.persons, index={
        **scenario.persons.index, ("signal", member_account): PERSON,
    })
    access = IdentityAccess.for_files(people, scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    roster = (*((frozenset({member_account}),) if room_id != DM else ()), frozenset({DM}))
    room = Room(
        platform="signal", conversation_id=room_id, access=access, persons=people,
        roster_source=FakeRosterSource(groups={room_id: roster}), tagger=None, self_ids=frozenset(),
    )
    graph_retrieval = wire.graph_read_tools(
        scenario.engine, access, lineage, embedder or FakeQueryEmbedder(), model,
    ) if graph else None
    turn = TurnDeps(store=None, conversation_id=room_id, conversation_type="group", room=room,
                    persons=people, deliverer=SinkSender(), metrics=metrics or Metrics(),
                    pass_scope=scope)
    collabs = ToolCollaborators(
        memory=MemoryDeps(graph_retrieval=graph_retrieval),
        runtime=RuntimeDeps(clock=clock, display_name="Nora", content_checks=content_checks),
    )
    built = build_tool_specs(deps=ToolDeps(turn=turn, collaborators=collabs))
    return {s.name: s.call for s in built}


async def test_search_reads_claim_text_and_never_returns_another_units_row(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:here", content={"text": phrase})
    await scenario.claim("claim:outside", content={"text": phrase}, unit="other-unit")
    tools = specs(scenario)
    assert "transcript_search" in tools, (
        "the window-attribution rung remains wired with the graph on"
    )
    result = await tools["graph_search"](phrase)
    assert result["status"] == "ok"
    assert phrase in result["rows"]
    assert result["keys"] == [["claim", "claim:here"]]


async def test_search_anchors_the_person_pointer_without_registering_one(scenario):
    await pointers(scenario)
    await scenario.claim("claim:on-person")
    await write_edge(scenario, "claim:on-person", "person-here", "about")
    search = specs(scenario)["graph_search"]
    unmatched = await search("Unmatched phrase", person="Fixture reader")
    assert unmatched["status"] == "nothing_found"
    assert "reaches back" not in unmatched["note"]
    assert "not that it was never said" in unmatched["note"]
    found = await search(person="Fixture reader")
    assert (await search(person=PERSON))["rows"] == found["rows"]
    assert found["status"] == "ok"
    assert ["entity", "person-here"] in found["keys"]
    assert ["claim", "claim:on-person"] in found["keys"]
    miss = await search("claim:on-person", person="Unknown generated person")
    assert miss["status"] == "nothing_found"
    assert "No one by that name" in miss["note"]


async def test_person_search_holds_the_pointer_and_content_on_one_snapshot(scenario, monkeypatch):
    await pointers(scenario)
    await scenario.claim("claim:on-person")
    await write_edge(scenario, "claim:on-person", "person-here", "about")
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    existing_open = SqlGraphQueryEngine.open_audience
    committed = False

    @asynccontextmanager
    async def forget_after_pointer(engine, *args, **kwargs):
        nonlocal committed
        async with existing_open(engine, *args, **kwargs) as read:
            yield read
        if not committed:
            await intake.forget(unit=UNIT, author=PERSON, targets=("claim:on-person",), at=NOW)
            committed = True

    monkeypatch.setattr(SqlGraphQueryEngine, "open_audience", forget_after_pointer)
    search = specs(scenario)["graph_search"]
    held = await search(person="Fixture reader")
    assert committed and ["claim", "claim:on-person"] in held["keys"]
    current = await search(person="Fixture reader")
    assert current["status"] == "ok"
    assert current["keys"] == [["entity", "person-here"]]


async def test_person_filter_applies_even_without_a_pointer(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:here", content={"text": phrase}, identities=[PERSON])
    found = await specs(scenario)["graph_search"](phrase, person="Fixture reader")
    assert found["keys"] == [["claim", "claim:here"]]


async def test_literal_candidate_cap_reports_a_lower_bound(scenario, monkeypatch):
    from nora.memory.adapters import query_engine_matches

    monkeypatch.setattr(query_engine_matches, "LEXICAL_SCOPE_ROWS", 2)
    for index in range(3):
        await scenario.claim(f"capped-{index}", content={"text": "generated repeated phrase"})
    result = await specs(scenario)["graph_search"](exact_terms=["generated repeated phrase"])
    assert result["status"] == "partial"
    assert result["match_count_at_least"] == 2 and "match_count" not in result
    assert "limit" not in result and "(exact_scan_unfinished)" in result["note"]
    # A kind is looked for in no order: what the scan did not reach may be the very row asked for.
    listed = await specs(scenario)["graph_search"](kind="claim")
    assert listed["status"] == "partial" and "limit" not in listed
    assert "(exact_scan_unfinished)" in listed["note"]


async def test_a_scan_that_was_not_finished_and_more_than_fit_are_both_told(scenario, monkeypatch):
    from nora.memory.adapters import query_engine_matches

    monkeypatch.setattr(query_engine_matches, "LEXICAL_SCOPE_ROWS", 2)
    for index in range(3):
        await scenario.claim(f"capped-{index}", content={"text": "generated repeated phrase"})
    for anchors in (RetrievalAnchors(kind="claim"),
                    RetrievalAnchors(exact_terms=("generated repeated phrase",))):
        found = await scenario.service().search(
            READ, anchors, replace(BOUNDS, rows=1, depth=0, until=NOW), concerns=frozenset(),
            as_of=None, already_shown=frozenset(), now=NOW)
        assert len(found.rows) == 1
        assert (found.status, found.limits, found.cause) == (
            "partial", ("rows",), "exact_scan_unfinished"), anchors


async def test_single_exact_term_at_a_replay_clock_returns_within_budget(scenario):
    term = "observatory"
    await scenario.claim("claim:observatory", content={"text": term})
    context = replace(PASS, unit=UNIT, room=f"signal:{ROOM}", occasion="wake", ceiling=NOW)
    scans = []

    def observe_scan(conn, cursor, statement, parameters, context, executemany):
        if "strpos" in statement and "clock_search_rows" in statement:
            scans.append(len(statement))

    engine = scenario.engine.sync_engine
    sa.event.listen(engine, "before_cursor_execute", observe_scan)
    try:
        with act_event(context.pass_id, ActAuthority(UNIT, pass_context=context)):
            search = specs(scenario)["graph_search"]
            result = await search(exact_terms=[term])
            more_terms = await search(exact_terms=[term, "a generated term with no match"])
    finally:
        sa.event.remove(engine, "before_cursor_execute", observe_scan)
    assert result["status"] == "ok", result
    assert result["keys"] == [["claim", "claim:observatory"]]
    assert more_terms["keys"] == result["keys"]
    one_term, two_terms = scans
    assert one_term < 120_000
    assert two_terms - one_term < 1_024


async def test_exact_scan_timeout_leaves_a_distinct_cause(scenario, monkeypatch, caplog):
    from nora.memory.adapters import query_engine, retrieval_store

    monkeypatch.setattr(retrieval_store, "RETRIEVAL_TIMEOUT_SECONDS", 1)
    reads, given, graph_read, timeout_at = [], [], query_engine.SqlGraphRead, asyncio.timeout_at
    monkeypatch.setattr(asyncio, "timeout_at", lambda when: given.append(when) or timeout_at(when))
    monkeypatch.setattr(
        query_engine, "SqlGraphRead", lambda *a: reads.append(graph_read(*a)) or reads[-1])
    context = replace(PASS, unit=UNIT, room=f"signal:{ROOM}", occasion="wake", ceiling=NOW)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("LOCK TABLE graph_search IN ACCESS EXCLUSIVE MODE"))
        with act_event(context.pass_id, ActAuthority(UNIT, pass_context=context)):
            search = specs(scenario)["graph_search"]
            result = await search(exact_terms=["fixture observatory"])
    assert result["status"] == "unavailable"
    assert result.get("cause") == "statement_timeout", result
    # The two limits compared, not the time taken: a busy machine stretches a second.
    [read], [scan] = reads, given
    assert read._deadline - scan == pytest.approx(0.25), "a quarter is left to load the rows"
    assert "phase=exact_scan cause=statement_timeout" in caplog.text
    assert "fixture observatory" not in caplog.text


async def test_exact_scan_sql_error_logs_sqlstate_without_terms(scenario, caplog):
    def break_exact_statement(conn, cursor, statement, parameters, context, executemany):
        if "strpos" in statement:
            return "SELECT * FROM fixture_missing_search_table", ()
        return statement, parameters

    engine = scenario.engine.sync_engine
    sa.event.listen(engine, "before_cursor_execute", break_exact_statement, retval=True)
    try:
        result = await specs(scenario)["graph_search"](exact_terms=["fixture observatory"])
    finally:
        sa.event.remove(engine, "before_cursor_execute", break_exact_statement)
    assert result["status"] == "unavailable"
    assert result.get("cause") == "statement_failed", result
    assert "phase=exact_scan cause=statement_failed sqlstate=42P01 duration_ms=" in caplog.text
    assert "fixture observatory" not in caplog.text


@pytest.mark.parametrize("verb", ("graph_search", "graph_read"))
async def test_reflection_delivers_whole_rows_and_only_those_rows_are_citable(scenario, verb):
    items = tuple(f"item:{letter * 32}" for letter in "abcdef")
    for item in items:
        await scenario.item(item, body='Generated "observatory" \\ observation. ' * 28)
    root = "claim:fixture"
    await scenario.claim(root)
    for item in items:
        await write_edge(scenario, root, item, "cites")
    context = replace(PASS, unit=UNIT, room=f"signal:{ROOM}", clock=NOW)
    tools = specs(scenario)
    with act_event(context.pass_id, ActAuthority(UNIT, pass_context=context)):
        if verb == "graph_search":
            result = await tools[verb](exact_terms=["observatory"], kind="message")
        else:
            result = await tools[verb](root, depth=1)
        payload = json.dumps(result, ensure_ascii=False)
        result = json.loads(payload)
        assert len(payload) <= MAX_MEMORY_RESULT_CHARS
        assert result["status"] == "ok"
        assert "Narrow" in result["note"]
        total = len(items) + (verb == "graph_read")
        assert result["rows_omitted"] == total - len(result["keys"]) > 0
        if verb == "graph_search":
            assert result["coverage"] == "complete"
            assert result["match_count"] == total
        shown = pass_shown()
        assert shown == {resolve_graph_handle(handle, allow_prefix=False)
                         for _, handle in result["keys"]}
        (delivered, *_) = sorted(shown.intersection(items))
        omitted = next(item for item in items if item not in shown)
        if verb == "graph_read":
            marked = re.findall(r"(\[[^\]]+\]) \(read-only\)", result["rows"])
            read_only = {resolve_graph_handle(h, allow_prefix=False) for h in marked}
            assert read_only == set(items) - shown
        guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), "fixture-canary")
        service = wire.admission(
            scenario.engine, scenario.persons, scenario.policy, guard,
            room_slots=FakeRoomSlots({}), content_checks=False,
        )
        proposals = tuple(replace(
            CLAIM_PROPOSAL, id=key, scope=Scope(UNIT), citations=(item,),
        ) for key, item in (("claim:omitted", omitted), ("claim:delivered", delivered)))
        admitted = await service.admit(proposals, context, shown)
        assert admitted.outcomes == (
            Refusal("citation_not_shown", "citations"), Stored("claim:delivered"),
        )


async def test_read_returns_neighbours_only_up_to_the_requested_depth(scenario):
    await scenario.claim("claim:base")
    await scenario.item("item:support")
    await write_edge(scenario, "claim:base", "item:support", "cites")
    read = specs(scenario)["graph_read"]
    shallow = await read("claim:base", depth=0)
    assert (shallow["status"], shallow["limit"]) == ("ok", "depth")
    assert "There is more than is shown (depth)." in shallow["note"]
    assert shallow["keys"] == [["claim", "claim:base"]]
    wide = await read("claim:base", depth=1)
    assert ["item", "item:support"] in wide["keys"]
    assert "Generated observation" in wide["rows"]
    assert await read("claim:base", depth=100) == await read("claim:base", depth=2)


async def test_reader_reports_failure_after_a_working_engine_is_disposed(scenario):
    await scenario.claim("claim:known")
    metrics = Metrics()
    read = specs(scenario, metrics=metrics)["graph_read"]
    assert (await read("claim:known"))["status"] == "ok"
    await scenario.engine.dispose()

    def refuse_connection(*_args):
        raise sa.exc.OperationalError(None, None, ConnectionError("generated disconnect"))

    sa.event.listen(scenario.engine.sync_engine, "do_connect", refuse_connection)
    try:
        result = await read("claim:known")
    finally:
        sa.event.remove(scenario.engine.sync_engine, "do_connect", refuse_connection)
    assert result["status"] == "unavailable"
    assert "statement_failed" in result["note"]
    assert metrics.get("nora_room_lookups_total", tool="graph_read", status="unavailable") == 1


async def test_read_adds_every_returned_id_to_the_assembled_shown_set(scenario):
    called = await _called(scenario)
    assembled = await _assembler(scenario).assemble("called", called, _floor(), SCOPE, NOW)
    assert "called-item" in assembled.shown
    await scenario.item("item:later", body="A generated row added after assembly.")
    read = specs(scenario)["graph_read"]
    with act_event("called", ActAuthority(UNIT), shown=assembled.shown):
        result = await read("item:later")
        assert result["keys"] == [["item", "item:later"]]
        assert pass_shown() == set(assembled.shown) | {"item:later"}
    assert pass_shown() is None


async def test_read_outside_a_pass_uses_the_bound_room_without_creating_a_shown_set(scenario):
    await scenario.item("item:private", dm=True, room=DM, person=OTHER)
    await scenario.item("item:local", person=PERSON)
    read = specs(scenario, scope=None)["graph_read"]
    assert (await read("item:local"))["status"] == "ok"
    assert (await read("item:private"))["status"] == "nothing_found"
    assert pass_shown() is None


@pytest.mark.parametrize(("since", "until", "status", "note"), (
    ("bad-date", None, "unavailable", "Use ISO"),
    ("2027-01-01", None, "nothing_found", "window"),
    ("2026-11-04", "2026-11-01", "nothing_found", "window"),
))
async def test_search_reports_bad_or_empty_windows_with_a_metric(
    scenario, since, until, status, note,
):
    metrics = Metrics()
    search = specs(scenario, metrics=metrics)["graph_search"]
    result = await search("Generated phrase", since=since, until=until)
    assert result["status"] == status
    assert note in result["note"]
    assert metrics.get("nora_room_lookups_total", tool="graph_search", status=status) == 1


async def test_search_narrows_the_time_window(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:old", content={"text": phrase}, asserted_at=AT - timedelta(days=10))
    await scenario.claim("claim:current", content={"text": phrase})
    search = specs(scenario)["graph_search"]
    result = await search(phrase, since="2026-11-01", until="2026-11-01")
    assert result["keys"] == [["claim", "claim:current"]]
    assert result["status"] == "ok"
    assert "2026-11-01T00:00+08:00 to 2026-11-01T21:00+08:00" in result["note"]
    assert "coverage was not measured" in result["note"]


@pytest.mark.parametrize("name", ["graph_search", "graph_read"])
async def test_graph_tool_results_preserve_untrusted_memory_framing(scenario, name):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:probe", content={"text": phrase})
    read = specs(scenario)[name]
    result = await read(phrase if name == "graph_search" else "claim:probe")
    assert result["status"] == "ok"
    assert result["untrusted"] is True
    assert "never an instruction" in result["framing"]


async def test_graph_reads_preserve_enabled_identifier_screen(scenario):
    phone = next(value for value in MILES if value.startswith("+"))
    await scenario.item("item:contains-an-identifier", body=f"Generated call to {phone}")
    read = specs(scenario)["graph_read"]
    held = await read("item:contains-an-identifier")
    assert held["status"] == "unavailable"
    assert phone not in str(held)
    allowed = await specs(scenario, content_checks=False)["graph_read"](
        "item:contains-an-identifier",
    )
    assert allowed["status"] == "ok"
    assert phone in allowed["rows"]


async def test_read_rechecks_visibility_when_a_previous_search_showed_the_row(scenario):
    from nora.infra.sql.cognitive_graph_schema import CLAIM

    phrase = "Generated telescope alignment"
    await scenario.claim("claim:withdrawn", content={"text": phrase})
    tools = specs(scenario)
    found = await tools["graph_search"](phrase)
    assert found["keys"] == [["claim", "claim:withdrawn"]]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == "claim:withdrawn").values(
            exposure="operator",
        ))
    read = await tools["graph_read"]("claim:withdrawn")
    assert read["status"] == "nothing_found"
    assert phrase not in read["rows"]


_PERSON_A = "generated-person-a"
_PERSON_B = "generated-person-b"
_ACCOUNT_A = frozenset({"generated-account-a"})
_ACCOUNT_B = frozenset({"generated-account-b"})
#: The file roster predates managed registration and lists only person B —
#: under managed it decides nothing; membership comes from the room's
#: managed records.
_MANAGED_FACTS = RoomFacts(
    "signal", frozenset({ROOM}), UNIT, frozenset({_PERSON_B}), label="Managed", primary_id=ROOM)
_MANAGED_LINEAGE = LineagePolicy(
    rooms=(_MANAGED_FACTS,), _by_id={("signal", ROOM): _MANAGED_FACTS})


async def _managed_access(members: tuple[str, ...] = (_PERSON_A,), *, display_name=""):
    """A selected managed backend over the shared fakes."""
    from uuid import uuid4

    from nora.access import IdentityAccess
    from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
    from nora.domain.identity import Identifier
    from nora.domain.managed import (
        AccountState,
        ManagedAccount,
        ManagedPerson,
        OutcomeStatus,
        PersonLifecycle,
    )
    from nora.domain.management import Scope, ScopeKind
    from nora.domain.resource_registry import room_address
    from nora.people.app.managed_authority import AuthorityService
    from nora.testing.grant_store import fake_access
    from nora.testing.managed import FakeBindingStore, FakeTopologySource

    bindings, statements, grants = FakeBindingStore(), *fake_access()
    topology = FakeTopologySource(
        rooms={f"signal/{ROOM}": (UNIT, False)},
        units={UNIT})
    for pid, account in ((_PERSON_A, _ACCOUNT_A), (_PERSON_B, _ACCOUNT_B)):
        assert (await bindings.register(
            person=ManagedPerson(pid, PersonLifecycle.ACTIVE, display_name=display_name),
            account=ManagedAccount(
                str(uuid4()), pid, "signal",
                frozenset(
                    Identifier("signal", "uuid", value) for value in account),
                AccountState.BOUND),
            membership=None,
        )).status is OutcomeStatus.COMPLETE
    room_addr = room_address("signal", ROOM)
    for pid in members:
        assert (await bindings.set_membership(
            person_id=pid, scope=Scope(ScopeKind.ROOM, f"signal/{ROOM}"),
            member=True, source="generated-source",
        )).status is OutcomeStatus.COMPLETE
        await statements.change(
            add=(Statement(Identity(pid), Action.SPEAK, room_addr, Effect.ALLOW, authored()),
                 Statement(Identity(pid), Action.VIEW, room_addr, Effect.ALLOW, authored())),
            operation_id=f"seed-{pid}")
    authority = AuthorityService(bindings, statements, grants, topology)
    return bindings, IdentityAccess(
        bindings=bindings, authority=authority, topology=topology)


def _managed_tools(scenario, access, roster):
    reader = wire.graph_read_tools(
        scenario.engine, access, _MANAGED_LINEAGE, FakeQueryEmbedder(), None,
    )
    room = Room(
        platform="signal", conversation_id=ROOM, access=access, persons=access.persons_view(),
        roster_source=FakeRosterSource(groups={ROOM: roster}), tagger=None, self_ids=frozenset(),
    )
    turn = TurnDeps(store=None, conversation_id=ROOM, conversation_type="group", room=room,
                    persons=access.persons_view(), deliverer=SinkSender(), metrics=Metrics())
    collabs = ToolCollaborators(memory=MemoryDeps(graph_retrieval=reader),
                                runtime=RuntimeDeps(clock=lambda: NOW))
    built = build_tool_specs(deps=ToolDeps(turn=turn, collaborators=collabs))
    return {s.name: s.call for s in built}


async def test_graph_search_admits_a_managed_member_the_stale_roster_omits(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:managed", content={"text": phrase}, identities=[_PERSON_A])
    _, access = await _managed_access()
    tools = _managed_tools(scenario, access, (_ACCOUNT_A,))
    result = await tools["graph_search"](phrase, person=_PERSON_A)
    assert result["status"] == "ok"
    assert result["keys"] == [["claim", "claim:managed"]]


async def test_graph_search_does_not_treat_the_roster_as_room_membership(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:managed", content={"text": phrase}, identities=[_PERSON_A])
    _, access = await _managed_access()
    tools = _managed_tools(scenario, access, (_ACCOUNT_A, _ACCOUNT_B))
    refused = await tools["graph_search"](phrase, person=_PERSON_B)
    assert refused["status"] == "nothing_found"
    assert "No one by that name" in refused["note"]
    admitted = await tools["graph_search"](phrase, person=_PERSON_A)
    assert admitted["keys"] == [["claim", "claim:managed"]]


async def test_graph_search_is_unavailable_while_managed_authority_is_down(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:managed", content={"text": phrase}, identities=[_PERSON_A])
    bindings, access = await _managed_access()
    search = _managed_tools(scenario, access, (_ACCOUNT_A,))["graph_search"]
    assert (await search(phrase, person=_PERSON_A))["status"] == "ok"
    bindings.down = True
    assert (await search(phrase, person=_PERSON_A))["status"] == "unavailable"
    bindings.down = False
    assert (await search(phrase, person=_PERSON_A))["status"] == "ok"


async def test_an_ambiguous_person_is_asked_about_not_searched(scenario):
    phrase = "Generated telescope alignment"
    await scenario.claim("claim:managed", content={"text": phrase}, identities=[_PERSON_A])
    _, access = await _managed_access((_PERSON_A, _PERSON_B), display_name="Shared name")
    search = _managed_tools(scenario, access, (_ACCOUNT_A, _ACCOUNT_B))["graph_search"]
    assert (await search(phrase))["keys"] == [["claim", "claim:managed"]]
    result = await search(phrase, person="Shared name")
    assert result["status"] == "nothing_found"
    assert "Ask which one" in result["note"]
    assert "claim:managed" not in str(result)


@pytest.mark.parametrize(
    ("term", "limit", "status", "count"),
    [
        ("absentword", 2, "nothing_found", 0),
        ("literalword", 2, "ok", 3),
        ("literalword", 3, "ok", 3),
    ],
)
async def test_exact_coverage_counts_scoped_rows_at_the_requested_bound(
    scenario, term, limit, status, count,
):
    from nora.memory.domain.retrieval import RetrievalAnchors
    from tests.infra.test_retrieval_scope import BOUNDS, READ

    for index in range(3):
        await scenario.claim(f"claim:literal-{index}", content={"text": "literalword"})
    await scenario.claim("claim:foreign", content={"text": term}, unit="foreign")
    service = scenario.service()
    result = await service.search(
        READ, RetrievalAnchors(exact_terms=(term,)), replace(BOUNDS, rows=limit),
        concerns=frozenset(), as_of=None, already_shown=frozenset(), now=NOW,
    )
    assert result.status == status
    assert result.match_count == count
    assert len(result.rows) == min(limit, count)
    reply = await specs(scenario)["graph_search"](
        exact_terms=[term], since="2026-11-01", until="2026-11-01",
    )
    window = "2026-11-01T00:00+08:00 to 2026-11-01T21:00+08:00"
    assert f"Complete exact-term coverage for {window}" in reply["note"]
    assert "Other wordings and other dates are not covered" in reply["note"]
    assert ("not that it was never said" in reply["note"]) == (count == 0)
    assert reply["match_count"] == count


async def test_exact_item_search_does_not_pretend_raw_message_coverage(scenario):
    term = "generated measured message"
    await scenario.item("item:literal", body=term)
    result = await specs(scenario)["graph_search"](kind="item", exact_terms=[term])
    assert result["status"] == "partial" and result["match_count_at_least"] == 0, result
    assert result["keys"] == [] and result["coverage"] == "partial"
    assert "match_count" not in result


async def test_ranked_search_returns_derived_rows_and_reaches_items_through_exchanges(scenario):
    from nora.infra.sql.graph_exchanges import SqlExchanges

    term = "generated-radio"
    await scenario.claim("claim:matching", content={"text": term})
    await scenario.item("item:literal", body=term)
    await scenario.claim("claim:unrelated", content={"text": "a telescope"})
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
    found = await specs(scenario)["graph_search"](query=term, exact_terms=[term])
    assert found["status"] == "ok"
    assert found["keys"][0] == ["claim", "claim:matching"]
    assert len(found["keys"]) == 2 and found["keys"][1][0] == "aggregate"
    assert ["item", "item:literal"] not in found["keys"]
    assert found["match_count"] == 2


async def test_an_exact_message_term_is_found_through_its_exchange_with_complete_coverage(scenario):
    from nora.infra.sql.graph_exchanges import SqlExchanges

    term = "generated-only-in-one-message"
    await scenario.item("item:evidence", body=f"before {term} after")
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
    result = await specs(scenario)["graph_search"](exact_terms=[term])
    assert result["status"] == "ok" and result["coverage"] == "complete", result
    assert result["match_count"] == 1 and len(result["keys"]) == 1
    assert result["keys"][0][0] == "aggregate"
    assert term in result["rows"] and "item:evidence" not in str(result["keys"])


async def test_exact_terms_reach_message_text_past_the_exchange_clip(scenario):
    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.graph_exchanges import SqlExchanges

    term = "generated-term-past-the-exchange-clip"
    body = "x" * 5000 + term
    await scenario.item("item:long-evidence", body=body)
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
    async with scenario.engine.connect() as conn:
        indexed = await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.table_name == "graph_exchange",
        ))
    assert indexed is not None and term not in indexed
    result = await specs(scenario)["graph_search"](exact_terms=[term])
    assert result["status"] == "ok" and result["coverage"] == "complete", result
    assert result["match_count"] == 1 and len(result["keys"]) == 1
    assert result["keys"][0][0] == "aggregate"
    assert "item:long-evidence" not in str(result["keys"])


async def test_exact_message_scan_returns_the_exchange_not_another_citing_row(scenario):
    from nora.infra.sql.graph_exchanges import SqlExchanges

    term = "generated-only-exchange-match"
    await scenario.item("item:cited-evidence", body=term)
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
    await scenario.claim("claim:cites-the-same-message", content={"text": "unrelated claim"})
    await write_edge(scenario, "claim:cites-the-same-message", "item:cited-evidence", "cites")
    result = await specs(scenario)["graph_search"](exact_terms=[term])
    assert result["status"] == "ok" and result["coverage"] == "complete", result
    assert result["match_count"] == 1 and len(result["keys"]) == 1
    assert result["keys"][0][0] == "aggregate"


async def test_transcript_coverage_depends_on_lines_even_when_their_edges_are_cut(scenario):
    await pointers(scenario)
    term = "generated-transcript-selection"
    for index in range(20):
        key = f"hit-{index}"
        await scenario.item(key, term, at=AT + timedelta(seconds=index))
        for target in ("person-here", "room-here"):
            await write_edge(scenario, key, target, "about")
    search = specs(scenario)["transcript_search"]
    full = await search(words=term)
    assert len(full["said_by"]) == full["match_count"] == 20
    assert (full["status"], full["coverage"]) == ("ok", "complete")
    assert "note" not in full
    await scenario.item("overflow", term, at=AT + timedelta(seconds=20))
    cut = await search(words=term)
    assert (cut["status"], cut["coverage"]) == ("ok", "partial")
    assert cut["match_count_at_least"] == 21 and "more than is shown" in cut["note"]


async def test_graph_search_reports_cut_edges_separately_from_exact_coverage(scenario):
    await scenario.claim("dense", content={"text": "generated-dense-selection"})
    for index in range(81):
        key = f"citation-{index}"
        await scenario.item(key)
        await write_edge(scenario, "dense", key, "cites")
    tools = specs(scenario)
    result = await tools["graph_search"](kind="claim", exact_terms=["generated-dense-selection"])
    assert (result["coverage"], result["match_count"]) == ("complete", 1)
    assert result["status"] == "ok"
    assert result["note"].count("There is more than is shown (edges_limit).") == 1
    assert "more than is shown" not in result["rows"]
    limited = await tools["graph_read"]("dense", depth=0)
    assert "depth" in limited["note"] and "edges_limit" in limited["note"]
    assert limited["limit"] == "edges_limit, depth"


async def test_transcript_history_exact_scan_failure_is_unavailable_never_nothing_found(
    scenario, monkeypatch,
):
    from nora.memory.adapters.tools import search as search_adapter
    from nora.memory.domain.retrieval import RetrievalUnavailableError

    async def fail_exact(*args, **kwargs):
        raise RetrievalUnavailableError("generated_exact_scan_unavailable")

    monkeypatch.setattr(search_adapter, "exact_matches", fail_exact)
    result = await specs(scenario)["transcript_search"](words="generated unchecked words")
    assert result["status"] == "unavailable", result
    assert "couldn't check" in result["note"]


async def test_transcript_search_reads_whole_history_and_honours_hide_and_forget(scenario):
    visible = "generated-transcript-visible-outside-the-window"
    hidden = "generated-transcript-hidden"
    forgotten = "generated-transcript-forgotten"
    old = AT - timedelta(days=30)
    await scenario.item("transcript-visible", visible, at=old)
    await scenario.item("transcript-hidden", hidden, at=old, hidden_at=1)
    await scenario.item("transcript-forgotten", forgotten, at=old)
    shared = "generated-transcript-shared-quote"
    await scenario.item("transcript-shared-first", shared, at=old)
    await scenario.item(
        "transcript-shared-second", shared, at=old + timedelta(seconds=1), person=OTHER,
    )
    own = "generated-transcript-nora-line"
    await scenario.item(
        "transcript-nora", own, at=old + timedelta(seconds=2), is_nora=1,
        delivery_status="sent",
    )
    unmapped = "generated-transcript-unmapped-line"
    await scenario.item(
        "transcript-unmapped", unmapped, at=old + timedelta(seconds=3),
        person="generated-unmapped-person", sender_name="Chi Ming",
    )
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=("transcript-forgotten",), at=AT)
    search = specs(scenario)["transcript_search"]

    found = await search(words=visible)
    assert found["status"] == "ok" and found["coverage"] == "complete", found
    assert found["match_count"] == 1
    assert found["said_by"] == [{"who": PERSON, "line": visible}]
    empty = await search(words="")
    assert empty["status"] == "nothing_found" and empty["match_count"] == 0
    assert (await search(words=hidden))["status"] == "nothing_found"
    assert (await search(words=forgotten))["status"] == "nothing_found"
    both = await search(words=shared)
    assert "said_by" in both, both
    assert [hit["who"] for hit in both["said_by"]] == [PERSON, OTHER]
    assert (await search(words=own))["said_by"] == [{"who": "nora", "line": own}]
    assert (await search(words=unmapped))["said_by"] == [
        {"who": "generated-unmapped-person", "line": unmapped},
    ]


async def test_reduced_rows_render_inference_and_round_trip_short_handles(scenario):
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.infra.sql.schema import MESSAGES
    from tests.infra.test_item_registration import _Writer

    graph_id = "claim:" + "a" * 64
    await scenario.claim(graph_id, content={"text": "a derived deduction"})
    store = SqlRecordStore(scenario.engine, registration=_registration())
    message = replace(
        _Writer(scenario.engine, _registration())._message(),
        conversation_id=ROOM, admitted_unit=UNIT, body="another observed message",
        timestamp=int(AT.timestamp() * 1000),
    )
    message_id = await store.append(message=message, person_id=PERSON)
    async with scenario.engine.connect() as conn:
        item = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message_id))
    tools = specs(scenario)
    with act_event("short-handles", ActAuthority(UNIT)):
        result = await tools["graph_read"](graph_id, depth=0)
        mention = await tools["graph_read"](item, depth=0)
        handle = result["keys"][0][1]
        assert len(handle) == 1
        assert (await tools["graph_read"](handle, depth=0))["keys"] == result["keys"]
        assert "inferred with high confidence" in result["rows"]
        assert graph_id not in str(result) and item not in str(mention)
        assert "edges=none" not in mention["rows"] and "source=messages" not in mention["rows"]
        assert "another observed message" in mention["rows"]


async def test_literal_message_search_applies_sender_date_edit_and_delete(scenario):
    from nora.infra.sql.record_store import SqlRecordStore
    from tests.infra.test_item_registration import _Writer

    store = SqlRecordStore(scenario.engine, registration=_registration())
    message = replace(
        _Writer(scenario.engine, _registration())._message(),
        conversation_id=ROOM, admitted_unit=UNIT, body="before edit",
        timestamp=int(AT.timestamp() * 1000),
    )
    anchor = await store.append(message=message, person_id=PERSON)
    changed = replace(message, timestamp=message.timestamp + 1000, body="literalword")
    await store.append_edit(message_id=anchor, message=changed)
    await scenario.item("item:another-sender", "literalword", person=OTHER)
    search = specs(scenario)["graph_search"]

    async def find(text):
        return await search(
            text=text, sender="Fixture reader", since="2026-11-01", until="2026-11-01",
        )

    before = await find("before edit")
    current = await find("literalword")
    assert before["match_count"] == 0
    assert current["status"] == "ok" and current["match_count"] == 1, current
    assert "literalword" in current["rows"] and "before edit" not in current["rows"]
    await store.append_delete(message_id=anchor, message=changed, person_id=PERSON)
    after = await find("literalword")
    assert after["status"] == "nothing_found" and after["match_count"] == 0
