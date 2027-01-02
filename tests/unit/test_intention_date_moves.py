"""An intention's dates move only so often without news; every maintain carries a deadline."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nora.memory.domain.admission import Admitted, Refusal
from nora.memory.domain.admission_proposals import Condition, Revise, RowFacts
from nora.memory.domain.intention_operations import parse_intention_operation
from tests.builders import HONG_KONG
from tests.unit.test_cognitive_graph_admission import INTENTION, ITEM, NEW_INTENTION, PASS, _one

_REVISED_AT = datetime(2026, 12, 1, tzinfo=UTC)
_MOVED = replace(INTENTION, trigger={"at": 1}, delivery_mode="choose_moment",
                 asserted_at=_REVISED_AT)


def _move(base: RowFacts, cited: RowFacts, **changes: object) -> Admitted | Refusal:
    replacement = replace(NEW_INTENTION, trigger={"at": 1}, delivery_mode="choose_moment",
                          citations=(cited.id,))
    proposal = Revise(base=base.id, replacement=replace(replacement, **changes))
    return _one(proposal, extra=(base, cited))


def test_dates_moved_without_news_are_counted_and_stop_at_the_bound() -> None:
    old = replace(ITEM, id="older", asserted_at=_REVISED_AT - timedelta(days=1))
    moved = _move(replace(_MOVED, date_moves=2), old, trigger={"at": 2})
    assert isinstance(moved, Admitted) and moved.row.date_moves == 3
    assert _move(replace(_MOVED, date_moves=3), old, trigger={"at": 2}) == Refusal(
        "date_move_bound", "citations",
    )
    later = datetime(2026, 12, 9, tzinfo=UTC)
    assert _move(replace(_MOVED, date_moves=3), old, deadline=later) == Refusal(
        "date_move_bound", "citations",
    )
    kept = _move(replace(_MOVED, date_moves=3), old)
    assert isinstance(kept, Admitted) and kept.row.date_moves == 3
    opened = _one(replace(NEW_INTENTION, id="fresh"))
    assert isinstance(opened, Admitted) and opened.row.date_moves == 0


@pytest.mark.parametrize(
    ("cited", "news"),
    [
        (replace(ITEM, id="said"), True),
        (replace(ITEM, id="page", source="fetched_pages", table="fetched_pages",
                 author=None), True),
        (replace(ITEM, id="job", source="nora_act_outcome", table="nora_act_outcome",
                 author=None, finished_job=True), True),
        (replace(ITEM, id="own", author="nora"), False),
        (replace(ITEM, id="failed", source="nora_act_outcome", table="nora_act_outcome",
                 author=None), False),
        (replace(ITEM, id="attempt", source="nora_act", table="nora_act", author=None), False),
        (replace(ITEM, id="before", asserted_at=_REVISED_AT), False),
        (replace(ITEM, id="picture", source="media_item", table="media_item", author=None,
                 on_nora_message=True), False),
    ],
)
def test_only_news_recorded_since_the_last_revision_resets_the_count(
    cited: RowFacts, news: bool,
) -> None:
    if cited.asserted_at is None:
        cited = replace(cited, asserted_at=_REVISED_AT + timedelta(hours=1))
    decision = _move(replace(_MOVED, date_moves=3), cited, trigger={"at": 2})
    if news:
        assert isinstance(decision, Admitted) and decision.row.date_moves == 0
    else:
        assert decision == Refusal("date_move_bound", "citations")


def test_the_tool_parser_asks_every_maintain_for_a_deadline_drop_when() -> None:
    raw = {
        "op": "open", "content": "Keep an eye on the venue.", "form": "maintain",
        "condition": {"form": "act_event", "value": {"own_delivery": True}},
        "delivery": "when_it_comes_up", "owner": "nora", "owed_to": "author",
    }
    assert parse_intention_operation(raw, PASS,
                                     zone=HONG_KONG) == Refusal("invalid_field", "drop_when")
    deadline = {"form": "deadline", "value": {"at": "2027-01-01T00:00:00+00:00"}}
    assert not isinstance(parse_intention_operation({**raw, "drop_when": deadline}, PASS,
                                                    zone=HONG_KONG), Refusal)


def test_every_maintain_intention_carries_a_deadline_drop_when() -> None:
    maintain = replace(NEW_INTENTION, id="hold", form="maintain")
    assert _one(maintain) == Refusal("invalid_field", "drop_when")
    act_drop = replace(maintain, drop_when=Condition("act_event", {"own_delivery": True}))
    assert _one(act_drop) == Refusal("invalid_field", "drop_when")
    deadline = Condition("deadline", {"at": "2027-01-01T00:00:00+00:00"})
    assert isinstance(_one(replace(maintain, drop_when=deadline)), Admitted)


def test_a_time_restated_in_another_offset_is_no_move() -> None:
    utc = {"kind": "time", "at": "2026-12-25T10:00:00+00:00", "zone": "Asia/Hong_Kong"}
    local = {**utc, "at": "2026-12-25T18:00:00+08:00"}
    base = replace(_MOVED, trigger=utc, date_moves=3)
    old = replace(ITEM, id="older", asserted_at=_REVISED_AT - timedelta(days=1))
    kept = _move(base, old, trigger=local)
    assert isinstance(kept, Admitted) and kept.row.date_moves == 3
    later = {**utc, "at": "2026-12-26T10:00:00+00:00"}
    assert _move(base, old, trigger=later) == Refusal("date_move_bound", "citations")


def test_a_replay_judges_news_by_when_it_happened_not_when_it_was_ingested() -> None:
    ingested = replace(ITEM, id="late", asserted_at=_REVISED_AT + timedelta(days=5),
                       evidence_at=_REVISED_AT - timedelta(days=5))
    proposal = Revise(base=_MOVED.id, replacement=replace(
        NEW_INTENTION, trigger={"at": 2}, delivery_mode="choose_moment", citations=(ingested.id,),
    ))
    replay = replace(PASS, ceiling=_REVISED_AT + timedelta(hours=1))
    assert _one(proposal, extra=(replace(_MOVED, date_moves=3), ingested), context=replay) == (
        Refusal("date_move_bound", "citations")
    )
    happened = replace(ingested, evidence_at=_REVISED_AT + timedelta(minutes=30))
    decision = _one(proposal, extra=(replace(_MOVED, date_moves=3), happened), context=replay)
    assert isinstance(decision, Admitted) and decision.row.date_moves == 0
