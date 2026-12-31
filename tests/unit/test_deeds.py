"""Unit tests for pure deed folding and self-act evidence refusal."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nora.domain.lineage import Lineage
from nora.memory import ActAuthority, record_pass_handoff_note
from nora.memory.app.act_scope import act_event
from nora.memory.domain.admission import Admitted, Refusal, decide_admission
from nora.memory.domain.admission_proposals import (
    Condition,
    CreateClaim,
    CreateEntity,
    CreateIntention,
    Link,
    PassContext,
    ResolvedReferences,
    RoomReference,
    RowFacts,
    Scope,
)
from nora.memory.domain.deeds import DeedItem, fold_deed

AT = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
UNIT = "unit-a"
ROOM = "signal:room-1"


def _tool_item(
    item_id: str,
    tool: str,
    status: str = "ok",
    *,
    arguments: dict | None = None,
    result: list[str] | None = None,
    at: datetime = AT,
) -> DeedItem:
    payload = {
        "tool": tool,
        "native": True,
        "status": status,
        "arguments": arguments or {},
        "result": result or [],
    }
    return DeedItem(item_id, "tool_call", at, ROOM, "called", [json.dumps(payload)])


def test_answer_only_leaves_no_deed_but_handoff_note_does() -> None:
    reply_act = DeedItem(
        "act-1", "delivery", AT, ROOM, "called",
        {"act": "a1", "executor": "platform.reply", "destination": ROOM, "fulfils": True},
    )
    reply_outcome = DeedItem(
        "out-1", "outcome", AT + timedelta(seconds=1), ROOM, "called",
        {"act": "a1", "outcome": "done", "result": {"text": "Hello"}},
        outcome_seq=1,
    )
    reply_tool = _tool_item("tc-1", "message_send", "ok", arguments={"message": "Hello"})

    assert fold_deed(UNIT, "pass-1", False, AT, (reply_act, reply_outcome, reply_tool)) is None

    note = DeedItem(
        "note-1", "handoff_note", AT + timedelta(seconds=2), ROOM, "called",
        {"text": "Private reminder to revisit next week", "do_not_share": False},
    )
    deed = fold_deed(UNIT, "pass-1", False, AT, (reply_act, reply_outcome, reply_tool, note))
    assert deed is not None
    assert deed.outcome == "answered"
    assert deed.needs_answer is True
    assert deed.handoff_note_id == "note-1"
    assert "Private reminder" not in deed.text
    assert "note-1" not in deed.stimulus_items


@pytest.mark.parametrize(("cameras", "told"), [
    ((False, True, None), "Live call, camera on at some time: ended answered."),
    ((False, False), "Live call, camera not on while anybody spoke: ended answered."),
    ((False, None), "Live call: ended answered."),
])
def test_what_a_call_leaves_says_that_it_was_one_and_what_is_known_of_its_camera(cameras, told):
    lines = tuple(DeedItem(f"line-{n}", "spoken_line", AT, ROOM, "live",
                           {"heard": True, "camera": camera}) for n, camera in enumerate(cameras))
    deed = fold_deed(UNIT, "pass-1", False, AT, lines)
    assert deed is not None and deed.text == told


@pytest.mark.parametrize(("tool", "said"), [
    ("document_publish", "1 document publish (ok)"),
    ("document_set_status", "1 document set status (ok)"),
    (None, "1 document write (done)"),
])
def test_a_document_write_is_counted_once_under_what_was_done(tool: str | None, said: str) -> None:
    items = [
        DeedItem("act-d", "effect", AT, ROOM, "called",
                 {"act": "d1", "executor": "document.write", "destination": "document:1"}),
        DeedItem("out-d", "outcome", AT, ROOM, "called", {"act": "d1", "outcome": "done"},
                 outcome_seq=1),
    ]
    if tool is not None:
        items.append(_tool_item("tc-d", tool))
    deed = fold_deed(UNIT, "pass-1", False, AT, tuple(items))
    assert deed is not None
    assert deed.text == f"Called pass: {said}; ended failed."


async def test_a_lost_handoff_note_marks_the_record_and_never_fails_the_settled_send(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Envelope:
        async def record_handoff_note(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError(f"store down {args}")

    with act_event("trigger", ActAuthority(UNIT, None), Envelope()) as active:  # type: ignore[arg-type]
        assert await record_pass_handoff_note("Decided to wait for Friday") is False
        assert active.lost_tool_records == 1
    assert "RuntimeError" in caplog.text and "Friday" not in caplog.text


def test_tool_deed_hides_arguments_queries_and_results_and_rebuilds_identically() -> None:
    search = _tool_item(
        "tc-search",
        "web_search",
        "ok",
        arguments={"query": "secret-query-token"},
        result=["sensitive-result-payload"],
    )
    reply = _tool_item("tc-reply", "message_send", "ok", arguments={"message": "Reply body"})
    items = (search, reply)

    first = fold_deed(UNIT, "pass-2", False, AT, items)
    second = fold_deed(UNIT, "pass-2", False, AT + timedelta(hours=4), items)

    assert first is not None
    assert first == second
    assert first.outcome == "answered"
    assert first.needs_answer is False
    assert "web search" in first.text
    assert "secret-query-token" not in first.text
    assert "sensitive-result-payload" not in first.text
    assert "Reply body" not in first.text


@pytest.mark.parametrize(("occasion", "said"), [
    ("called", "Called pass: 1 web search (ok); ended answered."),
    ("proactive", "Proactive pass: 1 web search (ok); something was sent."),
])
def test_only_a_pass_that_somebody_called_can_answer(occasion: str, said: str) -> None:
    items = (_tool_item("search", "web_search"), _tool_item("word", "message_send"))
    deed = fold_deed(UNIT, "pass", occasion == "proactive", AT,
                     tuple(replace(item, occasion=occasion) for item in items))
    assert deed is not None
    assert (deed.text, deed.outcome) == (said, "answered")


def test_lost_tool_record_marks_deed_incomplete_and_needs_answer() -> None:
    reply = _tool_item("tc-reply", "message_send", "ok")
    lost = DeedItem("lost-1", "lost_tool", AT + timedelta(seconds=1), ROOM, "called", {"count": 1})

    deed = fold_deed(UNIT, "pass-3", False, AT, (reply, lost))

    assert deed is not None
    assert deed.incomplete is True
    assert deed.needs_answer is True
    assert "incomplete" in deed.text.casefold()


@pytest.mark.parametrize(
    ("reason", "expected_outcome"),
    [("timeout", "failed"), ("veto", "failed"), ("limit_turns", "cut_off")],
)
def test_called_failure_reads_as_failed_or_cut_off_not_silent(
    reason: str, expected_outcome: str,
) -> None:
    failure = DeedItem("fail-1", "failure", AT, ROOM, "called", [reason])
    deed = fold_deed(UNIT, "pass-4", False, AT, (failure,))

    assert deed is not None
    assert deed.outcome == expected_outcome
    assert deed.needs_answer is True
    assert "silent" not in deed.text.casefold()


@pytest.mark.parametrize(
    ("verdict", "result", "expected_label"),
    [
        ("done", {"summary": "Finished"}, "done"),
        ("failed", {"reason": "error"}, "failed"),
        ("failed", {"reason": "cancelled"}, "cancelled"),
    ],
)
def test_delegation_terminal_outcome_refolds_revision_and_text(
    verdict: str, result: dict, expected_label: str,
) -> None:
    delegation = DeedItem(
        "act-job", "delegation", AT, ROOM, "called",
        {"act": "job-1", "executor": "subagent.launch", "destination": "job-1"},
    )
    started = DeedItem(
        "out-start", "outcome", AT + timedelta(seconds=1), ROOM, "called",
        {"act": "job-1", "outcome": "uncertain", "result": {"status": "started"}},
        outcome_seq=1,
    )
    first = fold_deed(UNIT, "pass-5", False, AT, (delegation, started))
    assert first is not None and first.revision == 1 and "started" in first.text

    finished = DeedItem(
        "out-end", "outcome", AT + timedelta(minutes=2), ROOM, "called",
        {"act": "job-1", "outcome": verdict, "result": result},
        outcome_seq=2,
    )
    refolded = fold_deed(UNIT, "pass-5", False, AT, (delegation, started, finished))
    assert refolded is not None
    assert refolded.revision == 2
    assert refolded.needs_answer is True
    assert expected_label in refolded.text


@pytest.mark.parametrize(
    ("cited_id", "table", "kind", "basis", "output_kind"),
    [
        ("deed-1", "graph_deed", "aggregate", "computed", None),
        ("note-1", "nora_pass_output", "item", "observed", "handoff_note"),
        ("ans-1", "nora_pass_output", "item", "observed", "deed_answer"),
    ],
)
def test_self_act_evidence_refused_as_echo_except_claim_about_nora(
    cited_id: str, table: str, kind: str, basis: str, output_kind: str | None,
) -> None:
    ctx = PassContext(
        UNIT, None, False, "wake", "reflection", "wake:1", "trace-1", "model-1",
        rev_code="c", rev_instruction="i", rev_skill="s",
        rev_config="cfg", rev_identity="id", rev_policy="p",
    )
    nora_entity = RowFacts(
        f"{UNIT}:nora:nora", "entity", "observed", "admitted", UNIT,
        pointer_kind="nora", pointer_ref="nora",
    )
    person_entity = RowFacts(
        f"{UNIT}:identity:alice", "entity", "observed", "admitted", UNIT,
        pointer_kind="identity", pointer_ref="alice",
    )
    cited = RowFacts(
        cited_id, kind, basis, "live", UNIT, ROOM, False, (), "external", Lineage(),
        table=table, author="nora", output_kind=output_kind,
    )
    rows = {nora_entity.id: nora_entity, person_entity.id: person_entity, cited.id: cited}
    shown = frozenset(rows)
    refs = ResolvedReferences(
        rooms={ROOM: RoomReference(ROOM, UNIT, False)},
        identities={"alice": "alice", "nora": "nora"},
    )

    fact_about_person = CreateClaim(
        id="claim-person",
        basis="inferred",
        part="fact",
        content="Alice prefers tea.",
        reasoning="deduced",
        confidence="medium",
        citations=(cited_id,),
        links=(Link(type="about", source="claim-person", target=person_entity.id,
                    basis="inferred", reasoning="deduced", confidence="medium"),),
        scope=Scope(unit=UNIT, origin_room=ROOM),
    )
    decision = decide_admission(fact_about_person, ctx, shown, rows, refs)
    assert decision == Refusal("echo", "citations", cited_id)

    claim_about_both = CreateClaim(
        id="claim-both",
        basis="inferred",
        part="situation",
        content="Checked weather for Alice.",
        reasoning="deduced",
        confidence="medium",
        citations=(cited_id,),
        links=(
            Link(type="about", source="claim-both", target=nora_entity.id,
                 basis="inferred", reasoning="deduced", confidence="medium"),
            Link(type="about", source="claim-both", target=person_entity.id,
                 basis="inferred", reasoning="deduced", confidence="medium"),
        ),
        scope=Scope(unit=UNIT, origin_room=ROOM),
    )
    assert decide_admission(claim_about_both, ctx, shown, rows, refs) == Refusal(
        "echo", "citations", cited_id,
    )

    entity_proposal = CreateEntity(
        id="ent-1", basis="inferred", name="Topic", aliases=(),
        reasoning="deduced", confidence="medium", citations=(cited_id,),
        links=(), scope=Scope(unit=UNIT, origin_room=ROOM),
    )
    assert decide_admission(entity_proposal, ctx, shown, rows, refs) == Refusal(
        "echo", "citations", cited_id,
    )

    intention_proposal = CreateIntention(
        id="int-1", basis="committed", form="achieve", content="Follow up later.",
        owner="nora", owed_to="nora", delivery_mode="when_it_comes_up",
        condition=Condition("act_event", {"own_delivery": True}),
        citations=(cited_id,), links=(),
        scope=Scope(unit=UNIT, origin_room=ROOM),
    )
    assert decide_admission(intention_proposal, ctx, shown, rows, refs) == Refusal(
        "echo", "citations", cited_id,
    )

    # Positive control: claim about Nora's own acts citing the deed/note/answer is admitted.
    claim_about_nora = CreateClaim(
        id="claim-nora",
        basis="inferred",
        part="situation",
        content="Nora checked the forecast and shared the result.",
        reasoning="deduced",
        confidence="high",
        citations=(cited_id,),
        links=(Link(type="about", source="claim-nora", target=nora_entity.id,
                    basis="inferred", reasoning="deduced", confidence="high"),),
        scope=Scope(unit=UNIT, origin_room=ROOM),
    )
    admitted = decide_admission(claim_about_nora, ctx, shown, rows, refs)
    assert isinstance(admitted, Admitted)


def test_the_note_on_the_act_that_ended_the_pass_is_the_one_kept() -> None:
    notes = tuple(
        DeedItem(key, "handoff_note", AT, ROOM, "proactive", {"text": key, "ordinal": ordinal})
        for key, ordinal in (("a-last", 1), ("b-first", 0))
    )
    deed = fold_deed(UNIT, "pass-1", True, AT, notes)
    assert deed is not None and deed.handoff_note_id == "a-last"
    assert set(deed.items) == {"a-last", "b-first"}


def test_a_stored_trigger_links_the_deed_but_never_makes_one() -> None:
    started = DeedItem("start-1", "started", AT, ROOM, "called", {"by": "message-1"})
    reply = _tool_item("tc-reply", "message_send")
    assert fold_deed(UNIT, "pass-1", False, AT, (started, reply)) is None
    deed = fold_deed(UNIT, "pass-1", False, AT, (started, reply, _tool_item("tc", "web_search")))
    assert deed is not None and deed.started_by == "message-1"
    assert "start-1" not in deed.stimulus_items


def test_an_outside_call_is_counted_once_and_an_uncertain_one_stays_uncertain() -> None:
    call = DeedItem("tc", "tool_call", AT, ROOM, "called", [json.dumps(
        {"tool": "server_named_this", "status": "ok", "arguments": {}, "result": []},
    )])
    act = DeedItem("act", "effect", AT, ROOM, "called",
                   {"act": "m1", "executor": "mcp.invoke", "destination": "mcp:x"})
    done = DeedItem("out", "outcome", AT, ROOM, "called", {"act": "m1", "outcome": "done"},
                    outcome_seq=1)
    settled = fold_deed(UNIT, "pass-1", False, AT, (call, act, done))
    unknown = fold_deed(UNIT, "pass-1", False, AT, (call, act))
    assert settled is not None and unknown is not None
    assert settled.text == "Called pass: 1 outside tool (ok); ended failed."
    assert unknown.text == (
        "Called pass: 1 mcp invoke (uncertain), 1 outside tool (ok); ended failed."
    )
