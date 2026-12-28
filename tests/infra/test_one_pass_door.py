"""`management` `passes/{id}` and `configuration-changes/{id}` at the public door over Postgres:
all the record may tell of one, no word of it, and one answer for whatever is not there."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import pytest
import sqlalchemy as sa

import nora.memory as memory
from nora.app.usage_api import UsageReads
from nora.infra.sql.one_pass import DID
from nora.infra.sql.schema_usage import MODEL_CALL
from nora.infra.sql.usage import SqlUsage
from nora.memory.domain.act_executors import EXECUTORS
from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome
from tests.infra.test_prices_door import CHANGES
from tests.infra.test_prices_door import door as priced_door  # noqa: F401 — a fixture
from tests.infra.test_retrieval_scope import UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_usage_door import CALL, PASSES, USAGE, costing, did, row
from tests.infra.test_usage_door import clock as clock
from tests.infra.test_usage_door import door as door
from tests.infra.test_usage_door import world as world
from tests.infra.test_usage_record import a_pass
from tests.infra.test_wake_runner import _stored_message
from tests.web.test_management_reach_api import ADMINS

WORDS = "GENERATED-WORDS"
DOCUMENT = "document:00000000-0000-4000-8000-000000000001"


def said(body: dict[str, Any]) -> dict[str, Any]:
    """An answer without what differs between any two."""
    return {name: part for name, part in body.items() if name not in ("when", "trace")}


async def acted(door: Any, *acts: tuple[str, Any, str, str]) -> None:
    """What the pass `p1` did: who carried each out, its kind, where to, and how it ended."""
    context = a_pass()
    authority = ActAuthority("family", room=context.room, pass_context=context)
    envelope = memory.wire.act_envelope(door.engine)

    async def _do() -> str:
        return WORDS

    await envelope.record_tool(authority, 0, {
        "name": "web_search", "input": {"query": WORDS}}, "success", [{"text": WORDS}])
    for ordinal, (executor, kind, where, verdict) in enumerate(acts):
        await envelope.perform(
            Act(ActIdentity(executor, "p1", ordinal), kind, where, authority, "unknown"),
            _do, lambda _, verdict=verdict: Outcome(verdict))  # type: ignore[misc]


async def test_one_pass_is_told_with_each_thing_it_did_and_none_of_its_words(door):
    await door.record.add_listed([costing("big", 10)])
    await door.record.add_calls([
        row("family", "p1", "called", duration_ms=1500, trace_id="t"),
        row("family", "p1", at=CALL.at + timedelta(seconds=3), model="small", job="helping",
            served_model="small-1", output_tokens=None, outcome="timeout"),
        row("family", "p2", "called"), row(None)])
    await acted(
        door, ("platform.reply", "delivery", "signal:room", "done"),
        ("platform.reply", "delivery", f"signal:{WORDS}", "failed"),
        ("platform.reply", "delivery", f"portal:{WORDS}", "uncertain"),
        ("document.write", "effect", DOCUMENT, "done"),
        ("bridge.music", "effect", WORDS, "done"),
        ("mcp.invoke", "effect", WORDS, "failed"), ("bridge.typing", "effect", WORDS, "done"))
    body = await door.get(f"{PASSES}/p1")
    told = body["payload"]
    assert not [word for word in (WORDS, DOCUMENT) if word in json.dumps(body)]
    [listed] = [one for one in await door.items(PASSES) if one["id"] == "p1"]
    assert {name: told[name] for name in listed} == listed
    assert [tuple(one.values())[1:] for one in told["calls"]] == [
        ("talking", "big", None, 1.5, "ok", 1_000_000, 400_000, 10_000),
        ("helping", "small", "small-1", 2.0, "timeout", 1_000_000, 400_000, None)]
    assert [one["tool"] for one in told["uses"]] == ["web_search"]
    # That something went to another place than the room she was in is not told of where.
    assert [(one["platform"], one["verdict"]) for one in told["sendings"]] == [
        ("signal", "arrived"), (None, "not_arrived"), (None, "uncertain")]
    assert [(one["act"], one["state"]) for one in told["acts"]] == [
        ("document", "done"), ("music", "done"), ("outside_tool", "failed")]
    assert told["kept"] == {"claims": 0, "intentions": 0}
    assert (told["costs"], told["calls_without_tokens"], told["calls_without_price"]) == (
        [{"currency": "USD", "amount": "6.9", "list_price": True}], 1, 1)
    assert (await door.get(f"{PASSES}/p2"))["payload"]["costs"] == told["costs"]


def test_everything_that_carries_out_an_act_is_told_or_left_out_by_name():
    left_out = {
        "bridge.typing": "a sign that she types", "discord.command_sync": "a start does it",
        "browser.stop": "the end of what was told", "computer.lifecycle": "a machine's own care"}
    acts = {name for name, one in EXECUTORS.items() if one.kind != "delivery"}
    assert acts == DID.keys() | left_out.keys() and not DID.keys() & left_out.keys()


async def test_what_a_pass_wrote_down_is_a_number_and_what_was_forgotten_is_in_none(scenario):
    record = SqlUsage(scenario.engine)
    await record.add_calls([row(UNIT, "pass", "wake"), row(UNIT, "other", "wake")])
    await _stored_message(scenario, "generated-said", WORDS)
    for name in ("generated-one", "generated-two"):
        await scenario.inferred_claim(name, "generated-said")
    await intention(scenario, "generated-plan", **{"pass": "pass"})
    reads = UsageReads(record, "UTC", str)
    one, other = await reads.one("pass"), await reads.one("other")
    assert one is not None and other is not None
    assert (one.kept.claims, one.kept.intentions, other.kept.claims) == (2, 1, 0)
    assert not [word for word in ("generated-", WORDS) if word in one.model_dump_json()]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE claim SET state = 'tombstoned', content = NULL WHERE id = 'generated-one'"))
    after = await reads.one("pass")
    assert after is not None and after.kept.claims == 1
    listed, _ = await record.unit_passes(limit=10)
    assert {p.id: (p.claims, p.intentions) for p in listed} == {"pass": (1, 1), "other": (0, 0)}


async def test_no_such_pass_is_one_answer_whatever_the_reason(door):
    await did(door, "ours", CALL.at)
    await door.record.add_calls([row(None)])
    async with door.engine.connect() as conn:
        private = (await conn.execute(sa.select(MODEL_CALL.c.id).where(
            MODEL_CALL.c.unit_key.is_(None)))).scalar_one()
    nothing = said(await door.get(f"{PASSES}/never-was"))
    assert (nothing["outcome"], nothing["payload"]) == ("nothing_found", None)
    for id_ in (str(private), "ours\0", "\ud7ff\u202e", "%", "n" * 129, "OURS", "ours "):
        response = await door.client.get(f"{PASSES}/{quote(id_)}", headers={
            "Authorization": "Bearer x"})
        assert response.status == 401  # who asks is always asked first
        assert said(await door.get(f"{PASSES}/{quote(id_)}")) == nothing, repr(id_)
    for person in (*({*ADMINS} - {"unitadmin"}), "viewer", "members"):
        assert said(await door.get(f"{PASSES}/ours", person)) == nothing, person
    assert (await door.get(f"{PASSES}/ours"))["outcome"] == "ok"


async def test_a_pass_that_cannot_be_read_is_unavailable_and_not_missing(door):
    await did(door, "ours", CALL.at)
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE nora_act_outcome RENAME TO away"))
    try:
        assert (await door.get(f"{PASSES}/ours"))["outcome"] == "unavailable"
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE away RENAME TO nora_act_outcome"))


async def test_what_the_passes_took_adds_up_to_what_the_usage_tells(door):
    await door.record.add_listed([costing("big", 10)])
    await door.record.add_calls([row("family", id_, "called", input_tokens=tokens)
                                 for id_, tokens in (("p1", 500_000), ("p1", 700_000),
                                                     ("p2", 900_000))])
    [whole] = await door.items(USAGE)
    parts = [(await door.get(f"{PASSES}/{id_}"))["payload"] for id_ in ("p1", "p2")]
    assert sum(float(one["costs"][0]["amount"]) for one in parts) == pytest.approx(
        float(whole["costs"][0]["amount"]))
    assert sum(len(one["calls"]) for one in parts) == whole["calls"]


async def test_one_change_is_told_as_the_list_has_it_and_only_to_who_may_see_the_list(
    priced_door,  # noqa: F811
):
    door = priced_door
    await door.record.add_calls([row(model="m"), row(model="n")])
    for model in ("m", "n"):
        await door.set(model, "1")
    listed = await door.items(CHANGES)
    assert len(listed) == 2
    for one in listed:
        assert (await door.get(f"{CHANGES}/{one['id']}"))["payload"] == one
    nothing = said(await door.get(f"{CHANGES}/{'0' * 32}"))
    assert (nothing["outcome"], nothing["payload"]) == ("nothing_found", None)
    for id_ in ("m", "m\0", listed[0]["id"].upper(), "%"):
        assert said(await door.get(f"{CHANGES}/{quote(id_)}")) == nothing, id_
    for person in ("viewer", "members"):
        assert said(await door.get(f"{CHANGES}/{listed[0]['id']}", person)) == nothing
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE managed_operation RENAME TO away"))
    try:
        assert (await door.get(f"{CHANGES}/{'0' * 32}"))["outcome"] == "unavailable"
        for id_ in ("0" * 31, "0" * 33, "0" * 5000, "A" * 32, "\u0660" * 32):
            assert said(await door.get(f"{CHANGES}/{quote(id_)}")) == nothing  # never looked for
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE away RENAME TO managed_operation"))


async def test_a_failed_pass_tells_only_a_known_reason_and_ignores_recovered_calls(door):
    await did(door, "lost", CALL.at, "lost")
    await did(door, "maybe", CALL.at, "unsure")
    await did(door, "old", CALL.at, "nothing", outcome="failed")
    await did(door, "quiet", CALL.at, "silent")
    acts = memory.wire.act_envelope(door.engine)
    for name, failure in (("declined", "refused_commit"), ("other", WORDS)):
        await did(door, name, CALL.at, "nothing")
        await acts.record_failure(ActAuthority("family", pass_context=a_pass(name)), failure)
    await door.record.add_calls([
        row("family", "retry", occasion="review", outcome="failed", error_type="rate_limited"),
        row("family", "retry", occasion="review", at=CALL.at + timedelta(seconds=5)),
        row("family", "retry", job="helping", at=CALL.at + timedelta(seconds=6),
            outcome="failed", error_type="provider_error"),
        row("family", "cut", occasion="wake", outcome="failed", error_type="restarted"),
        row("family", "cut", job="helping", at=CALL.at + timedelta(seconds=1)),
        row("family", "unknown", outcome="failed", error_type=WORDS),
        row("family", "waiting")])
    items = await door.items(PASSES)
    assert WORDS not in json.dumps(items)
    assert {one["id"]: (one["outcome"], one["reason"]) for one in items} == {
        "lost": ("failed", "not_delivered"), "maybe": ("done", None),
        "old": ("failed", "error"), "quiet": ("silent", None),
        "declined": ("failed", "refused"), "other": ("failed", "error"),
        "retry": ("done", None), "cut": ("failed", "restarted"),
        "unknown": ("failed", "error"), "waiting": ("unknown", None)}
    assert (await door.get(f"{PASSES}/cut"))["payload"]["reason"] == "restarted"


async def test_a_recovered_claim_proves_failure_but_no_restart(scenario):
    from tests.infra.test_retrieval_scope import AT
    from tests.infra.test_wake_claims import GROUP, POLICY, claim_store, stimulus

    await stimulus(scenario, "generated")
    store = claim_store(scenario)
    claim = await store.claim(GROUP, AT, POLICY)
    assert claim
    record = SqlUsage(scenario.engine)
    await record.add_calls([row(UNIT, claim.pass_id, "wake")])
    reads = UsageReads(record, "UTC", str)
    before = await reads.one(claim.pass_id)
    assert (before.outcome, before.reason) == ("running", None)
    await store.recover(AT + timedelta(hours=1), timedelta(minutes=1))
    after = await reads.one(claim.pass_id)
    assert (after.outcome, after.reason, after.taken_up_again) == ("failed", "error", None)


async def test_each_lookup_counts_but_a_change_does_not_and_only_measurements_are_told(door):
    await door.record.add_calls([row("family", "p1")])
    authority = ActAuthority("family", pass_context=a_pass())
    with memory.act_pass(authority, memory.wire.act_envelope(door.engine)):
        for index, (name, state) in enumerate((
            ("graph_read", "ok"), ("graph_search", "nothing_found"),
            ("graph_propose", "refused"), ("web_fetch", "timeout"),
            ("message_send", "unavailable"), ("outside", WORDS),
        )):
            use = {"name": name, "toolUseId": str(index), "input": {"words": WORDS}}
            if index == 0:
                memory.begin_pass_tool(use, native=True)
            await memory.record_pass_tool(use, state, [{"text": WORDS + "é"}] if not index else [])
    [listed] = await door.items(PASSES)
    assert listed["looked_at"] == [{"kind": "memory", "count": 2}, {"kind": "web", "count": 1}]
    detail = (await door.get(f"{PASSES}/p1"))["payload"]
    assert WORDS not in json.dumps([listed, detail])
    uses = detail["uses"]
    assert [(u["kind"], u["does"], u["state"], u["error"]) for u in uses] == [
        ("memory", "looks", "done", None), ("memory", "looks", "done", "not_found"),
        ("memory", "changes", "failed", "refused"), ("web", "looks", "failed", "timeout"),
        ("chat", "changes", "failed", "error"), (None, None, "uncertain", None)]
    assert uses[0]["seconds"] >= 0
    assert uses[0]["result_size"] == {"unit": "bytes", "amount": len(WORDS) + 2}
    assert all(u["seconds"] is None and u["result_size"] is None for u in uses[1:])


@pytest.mark.parametrize("outcome", [None, "failed"])
async def test_a_whole_page_including_its_cursor_takes_one_query(door, outcome):
    await door.record.add_calls([row("family", f"p{i}", outcome="failed") for i in range(51)])
    statements = []

    def saw_statement(*args):
        statements.append(args[2])

    sa.event.listen(door.engine.sync_engine, "before_cursor_execute", saw_statement)
    try:
        page, cursor = await door.record.unit_passes(limit=50, outcome=outcome)
    finally:
        sa.event.remove(door.engine.sync_engine, "before_cursor_execute", saw_statement)
    assert len(page) == 50 and cursor == (page[-1].began, page[-1].id)
    assert len(statements) == 1


async def test_the_stop_mark_on_a_recovered_reminder_cannot_prove_a_restart(scenario):
    from nora.memory.adapters.proactive_claims import SqlProactiveClaims
    from tests.infra.test_proactive_claims import DUE, seed_due

    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    [due] = await store.due_intentions(DUE)
    claim = await store.claim(due, DUE)
    assert claim
    record = SqlUsage(scenario.engine)
    await record.add_calls([row(UNIT, claim.pass_id, "proactive")])
    await store.recover(DUE + timedelta(hours=1), timedelta(minutes=1))
    after = await UsageReads(record, "UTC", str).one(claim.pass_id)
    assert (after.outcome, after.reason) == ("failed", "error")
