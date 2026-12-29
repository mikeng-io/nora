"""Every text a reflection can be shown, and every text it can store, is compared. A new source or a
new field fails here until it is compared too, or stands in a list below with the reason."""

from dataclasses import fields, replace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.domain.lineage import Lineage
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, INTENTION
from nora.infra.sql.schema import METADATA
from nora.memory.adapters.first_hand import CODED, TEXTS, repeated, said
from nora.memory.adapters.write_engine import _serialize
from nora.memory.domain.admission import Admitted
from nora.memory.domain.admission_proposals import (
    Condition,
    CreateClaim,
    CreateEntity,
    CreateIntention,
    RowFacts,
    Scope,
)
from nora.memory.domain.conditions import Comparison, IdentityEvent, ItemMatch, Predicate
from nora.memory.domain.events import Event, EventPlace
from nora.memory.domain.matters import is_chinese
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.memory.domain.skill_admission import SkillContent
from tests.infra.test_graph_propose import WAKE
from tests.infra.test_retrieval_scope import scenario as scenario

_HERS = "what Nora did or thought, never what somebody else said or where they were"
_WORDLESS = "it is shown as a kind, a number or a time"
_LOOKUP = "the answer of a lookup, which is not compared yet"
NOT_COMPARED = {
    **dict.fromkeys(("nora_act", "nora_pass_output", "graph_deed", "intention_verdict",
                     "lesson_tally", "claim_support", "watch_result"), _HERS),
    **dict.fromkeys(("message_reaction", "message_delete", "social_item_count", "social_poll",
                     "presence_event", "presence_trips", "presence_occupancy",
                     "presence_place_rhythm", "presence_corridors", "rollup_response",
                     "rollup_tie", "rollup_daybook", "forget_request", "dispute",
                     "intention_stop"), _WORDLESS),
    **dict.fromkeys(("fetched_pages", "nora_act_outcome", "computer_events", "tool_call_log"),
                    _LOOKUP),
    "social_item_state": "its place is read with its post",
    "presence_places": "it is shown by no row of its own, only by the stays there",
}
#: Columns of the compared sources that hold no words of their own, or that no row shows.
UNSAID = {
    "messages": "platform conversation_id conversation_type sender_id sender_name delivery_status "
                "raw_json created_at person_id external_files_json platform_message_id "
                "platform_message_ids_json mentions_json mention_persons_json direct_owner",
    "message_edit": "raw_json mentions_json mention_persons_json created_at",
    "graph_exchange": "platform conversation_id members", "media_item": "media_type filename role",
    "social_item": "network item_id person account source_kind tagged mentioned origin",
    "presence_stays": "subject_id person_id circle_id",
    "presence_derived_places": "subject_id circle_id source_kind saved_place_id",
    "rollup_colocation": "persons saved_place_id at_home_of homes_unknown",
    "rollup_outing": "persons saved_place_id",
    "activity_event": "activity_key source person_id event",
    "activity_session": "activity_key source person_id begin_event end_event coverage",
    "rollup_coplay": "activity_key coverage",
    "platform_observation": "event_id source_digest platform account_key conversation_id thread "
                            "object_ref operation target_key target_author_id actor_id "
                            "actor_status subject_ref time_quality source_revision "
                            "revision_scope coverage",
    "platform_object_state": "platform account_key conversation_id thread object_ref "
                             "revision_scope ordering coverage",
}
#: What a stored row holds beside words, by what it is.
CODES = {
    "a word of a closed list": "part grade attribute sort part_of_day form done_when_form "
                               "holds_while_form drop_when_form delivery_mode ending "
                               "source_ref_kind family field op",
    "an id, or a path of one": "owed_by owed_to owner circle place created_by identity_id platform "
                               "room graph_id path act_id about",
    "a time, or how it comes back": "repeats zone recurrence",
    "the address of what it cites, or the names of tools": "source_ref_value tools",
}
MARK, DIGEST = "zebra quartz", "ab" * 32
ATTACHED = f'[{{"sha256": "{DIGEST}"}}]'
WORDY = (sa.Text, sa.String, sa.JSON, pg.JSONB, sa.ARRAY, pg.ARRAY)


def _wordy(table):
    planes = set(EDGE.c.keys()) | {"graph_id", "build_id", "build_lineage"}
    return {c.name for c in table.c if isinstance(c.type, WORDY)} - planes


def test_every_source_is_compared_or_has_a_reason_not_to_be():
    assert not TEXTS.keys() & NOT_COMPARED.keys()
    assert TEXTS.keys() | NOT_COMPARED.keys() == ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()
    for source, text in TEXTS.items():
        silent = set(UNSAID[source].split())
        assert not {name for name in _wordy(METADATA.tables[source]) - silent
                    if name not in text}, source


READING = ("media_objects", {"sha256": DIGEST, "media_type": "image/jpeg", "title": "",
                             "description": MARK, "content": ""})
SHOWN = [
    ("messages", {"body": MARK}),
    ("messages", {"id": 7, "body": "hello"}, ("message_edit", {"message_id": 7, "body": MARK})),
    ("messages", {"media_json": ATTACHED}, READING),
    ("messages", {"media_json": ATTACHED}, ("media_objects", {
        "sha256": DIGEST, "media_type": "audio/ogg", "title": "Voice", "description": "",
        "content": MARK})),
    ("message_edit", {"body": MARK}), ("graph_exchange", {"text": f"Ana: {MARK}"}),
    ("media_item", {"sha256": DIGEST}, READING),
    *(("social_item", {name: MARK}) for name in ("caption", "alt_text", "location")),
    ("social_item", {"media_ref": f"other,{DIGEST}"}, READING),
    ("social_item", {"network": "n", "item_id": "i"},
     ("social_item_state", {"network": "n", "item_id": "i", "place": MARK})),
    ("presence_stays", {"address": MARK}),
    ("presence_stays", {"place_id": 3}, ("presence_derived_places", {"id": 3, "label": MARK})),
    ("presence_derived_places", {"label": MARK}), ("rollup_colocation", {"place_label": MARK}),
    *(("rollup_outing", {name: MARK}) for name in ("place_label", "district", "city")),
    *((source, {name: MARK}) for source in ("activity_event", "activity_session", "rollup_coplay")
      for name in ("activity", "title")),
    ("platform_observation", {"source_kind": "offer", "payload": {"options": [{"label": MARK}]}}),
    ("platform_object_state", {"source_kind": "offer", "source_state": {"question": MARK}}),
]


async def _hide_behind_empty_copies(conn, names):
    for name in names:
        await conn.execute(sa.text(f"CREATE TEMP TABLE {name} (LIKE {name})"))
        for (column,) in (await conn.execute(sa.text(
                "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(:name) "
                "AND attnum > 0 AND attnotnull AND NOT attisdropped"), {"name": name})).all():
            await conn.execute(sa.text(f'ALTER TABLE {name} ALTER "{column}" DROP NOT NULL'))


@pytest.mark.parametrize("case", SHOWN, ids=lambda case: " ".join(
    [case[0], *(name for name in case[1] if case[1][name] == MARK), *(c[0] for c in case[2:])]))
async def test_whatever_a_source_says_is_compared_under_the_id_it_is_shown_by(scenario, case):
    source, values, *beside = case
    async with scenario.engine.connect() as conn:
        await _hide_behind_empty_copies(conn, {source, *(name for name, _ in beside)})
        for name, held in ((source, {**values, "graph_id": "shown", "unit": "unit"}), *beside):
            await conn.execute(sa.insert(METADATA.tables[name]).values(**held))
        found = await repeated(conn, "unit", {"shown"}, {"content": f"The {MARK}."}, set(), set())
        assert found == {"shown"}
        assert not await repeated(conn, "unit", {"shown"}, {"content": "The zebra."}, set(), set())


def test_the_cases_name_every_compared_source():
    assert {case[0] for case in SHOWN} == TEXTS.keys()


def _row(kind, proposal, **facts):
    row = RowFacts(proposal.id, kind, proposal.basis, "live", "unit", lineage=Lineage(), **facts)
    return _serialize(Admitted(proposal, row, ()), WAKE)[0]


def test_every_word_that_a_row_stores_is_said():
    base = {"id": "row", "basis": "inferred", "scope": Scope("unit")}
    claim = CreateClaim(
        **base, content="content01", title="title01", summary="summary01", value="value01",
        prediction="prediction01", places=(EventPlace("place01", "circle", "id", "town01"),))
    place = Event(places=(EventPlace("event01"),), created_by="somebody")
    waits = CreateIntention(
        **base, content="content02", owner="nora", owed_to="nora", form="achieve",
        condition=Condition("untyped", "condition01"),
        drop_when=Condition("identity_event", {
            "identity_id": "somebody", "platform": "signal", "room": "group", "text": "drop01"}),
        trigger={"kind": "condition", "form": "identity_event", "value": {
            "identity_id": "somebody", "platform": "signal", "room": "group", "text": "wake01"}})
    holds = replace(waits, form="maintain", condition=Condition("untyped", "holds01"),
                    drop_when=Condition("deadline", "2098-11-05T12:00:00+08:00"),
                    trigger={"kind": "time", "at": "2098-11-05T12:00:00+08:00",
                             "zone": "Asia/Hong_Kong", "recurrence": {"every": "weekly"}})
    skill = replace(claim, part="skill", title=None, summary=None, value=None, prediction=None,
                    places=(), content={"name": "skill01", "when_to_load": "load01",
                                        "body": "body01", "tools": ["web_fetch"]})
    rows = {
        "claim": _row("claim", claim), "skill": _row("claim", skill),
        "entity": _row("entity", CreateEntity(**base, name="name01", aliases=("alias01",))),
        "waits": _row("intention", waits, event=place), "holds": _row("intention", holds),
    }
    assert {name: set(said(row)) for name, row in rows.items()} == {
        "claim": {"content01", "title01", "summary01", "value01", "prediction01", "place01",
                  "town01"},
        "skill": {"skill01", "load01", "body01"}, "entity": {"name01", "alias01"},
        "waits": {"content02", "condition01", "drop01", "wake01", "event01"},
        "holds": {"content02", "holds01"},
    }


def test_a_stored_field_is_compared_unless_it_is_known_to_be_a_code():
    codes = {name for names in CODES.values() for name in names.split()}
    assert CODED - set(EDGE.c.keys()) == codes
    assert {name for table in (CLAIM, ENTITY, INTENTION) for name in _wordy(table)} - codes - {
        "pointer_kind", "pointer_ref"} == {
        "content", "prediction", "title", "summary", "value", "places", "name", "aliases",
        "done_when", "holds_while", "drop_when", "trigger", "event"}
    assert not _wordy(EDGE)
    # What those that are no plain text are made of.
    held = {field.name for shape in (EventPlace, Event, SkillContent, IdentityEvent, Predicate,
                                     Comparison, ItemMatch) for field in fields(shape)}
    assert held - codes - set(EDGE.c.keys()) == {
        "name", "town", "when_to_load", "body", "text", "equals", "value", "places", "where",
        # Numbers, times and whole parts.
        "circle_id", "place_id", "looked_up", "point", "since", "until", "day", "due"}


def test_a_single_chinese_character_and_the_names_of_fields_are_no_words():
    assert list(said({"content": "Ben 的 2026 在 下個月"})) == ["2026", "下個", "個月"]
    # A wide Latin letter has a case, so it is looked up like any other word.
    assert is_chinese("下個") and not is_chinese("ＡＢＣＤ")
    assert list(said({"content": {"name": "rain", "body": "Fetch"}})) == ["rain", "fetch"]
