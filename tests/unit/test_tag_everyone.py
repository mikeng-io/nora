"""Tagging everyone wakes Nora: Instagram's THREAD range, the bridge wire and reflection's cue.

Discord, WhatsApp and the policy are pinned beside their parsers (`test_discord_parser`,
`test_whatsapp_parser`, `test_ingest_policy`); edits are in `test_tag_everyone_edits`.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from evals.replay_stimulus import _stored_message
from nora.domain.models import NormalizedMessage, parse_tags_everyone, recorded_raw_json
from nora.infra.sql.item_registration import message_graph_cues
from nora.ingest.policy import MentionPolicy
from nora.platform.bridge.rehydrate import message_from_dict, message_to_dict
from nora.platform.discord.parser import parse_discord_message
from nora.platform.instagram.parser import parse_event
from nora.platform.whatsapp.parser import parse_event as parse_whatsapp_event

ROOM = "1183780976338188"
NORA_FBID = "18247361241432477"
OTHER_FBID = "186217604552756"


def _instagram(mentions: list[dict]) -> dict:
    return {
        "kind": "message", "room_id": ROOM, "message_id": "mid.$m",
        "sender": {"fbid": OTHER_FBID, "igid": "246967358", "username": "example_handle"},
        "from_me": False, "timestamp_ms": 1789985625166, "text": "@everyone hi",
        "mentions": mentions, "reply_to": None, "media": None,
    }


def _everyone_of_a_room_without_nora() -> list[dict]:
    # The recorded shape: one THREAD entry whose fbid is the chat, a zero-length PROFILE entry
    # per member, and her own id absent from the list.
    return [
        {"fbid": ROOM, "offset": 0, "length": 9, "range_type": "THREAD"},
        {"fbid": OTHER_FBID, "offset": 0, "length": 0, "range_type": "PROFILE"},
    ]


# ── Discord and WhatsApp, from the platform's signal to the engage decision ──


def _discord(*, everyone: bool, content: str = "@everyone hi") -> SimpleNamespace:
    return SimpleNamespace(
        id=51778682880, author=SimpleNamespace(id=42, display_name="someone"),
        guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2), content=content,
        mentions=[], attachments=[], reference=None, stickers=[], embeds=[],
        mention_everyone=everyone,
    )


@pytest.mark.parametrize("words", ["@everyone hi", "@here hi"])
async def test_a_discord_everyone_or_here_wakes_her_and_the_same_words_without_the_flag_do_not(
    words,
):
    policy = MentionPolicy(frozenset({"100"}))
    tagged = parse_discord_message(_discord(everyone=True, content=words), own_id="100")
    untagged = parse_discord_message(_discord(everyone=False, content=words), own_id="100")

    assert tagged is not None and untagged is not None
    assert (await policy.should_engage(message=tagged)).reason == "everyone"
    assert (await policy.should_engage(message=untagged)).engage is False


def _whatsapp(**over) -> dict:
    event = {
        "type": "message", "id": "3EB0F1A2B3C4", "chat_jid": "152099000000000000@g.us",
        "is_group": True, "from_me": False, "sender_jid": "85290000100@s.whatsapp.net",
        "sender_phone": "85290000100", "sender_lid": "60000000000001", "push_name": "Alice",
        "text": "@all lunch?", "timestamp_ms": 1756963200000, "mentioned": [], "quoted": None,
        "media": [], "edit_of": None,
    }
    return {**event, **over}


async def test_a_whatsapp_tag_all_wakes_her_and_the_same_words_without_the_flag_do_not():
    policy = MentionPolicy(frozenset({"self-account-1"}))
    tagged = parse_whatsapp_event(_whatsapp(tags_everyone=True))
    untagged = parse_whatsapp_event(_whatsapp())

    assert tagged is not None and untagged is not None
    assert (await policy.should_engage(message=tagged)).reason == "everyone"
    assert (await policy.should_engage(message=untagged)).engage is False


# ── Instagram ────────────────────────────────────────────────────────────────


async def test_the_thread_range_wakes_her_even_when_her_own_id_is_missing():
    message = parse_event(_instagram(_everyone_of_a_room_without_nora()))

    assert message is not None and NORA_FBID not in message.mentions
    decision = await MentionPolicy(frozenset({NORA_FBID})).should_engage(message=message)
    assert (decision.engage, decision.reason) == (True, "everyone")


def test_the_thread_range_sets_the_flag_and_its_chat_id_stays_out_of_the_people():
    message = parse_event(_instagram(_everyone_of_a_room_without_nora()))

    assert message is not None
    assert message.tags_everyone is True
    assert ROOM not in message.mentions


async def test_a_one_person_tag_does_not_tag_everyone():
    """A real tag has a length and no THREAD entry: the flag stays down, her own tag still works."""
    someone = [{"fbid": OTHER_FBID, "offset": 0, "length": 15, "range_type": "PROFILE"}]
    message = parse_event(_instagram(someone))

    assert message is not None and message.tags_everyone is False
    decision = await MentionPolicy(frozenset({NORA_FBID})).should_engage(message=message)
    assert decision.engage is False


def test_the_words_everyone_with_no_thread_range_tag_nobody():
    message = parse_event(_instagram([]))

    assert message is not None and message.tags_everyone is False


# ── the bridge wire ──────────────────────────────────────────────────────────


def _tagged(*, everyone: bool) -> NormalizedMessage:
    return NormalizedMessage(
        platform="whatsapp", conversation_id="g1", conversation_type="group",
        sender_id="+85290000100", sender_name="Alice", timestamp=1, body="@all hi", raw={},
        tags_everyone=everyone,
    )


def test_the_flag_survives_the_bridge_wire_both_ways():
    for everyone in (True, False):
        wire = message_to_dict(_tagged(everyone=everyone))
        assert message_from_dict(wire).tags_everyone is everyone


def test_an_envelope_captured_before_the_flag_reads_as_not_tagging_everyone():
    wire = message_to_dict(_tagged(everyone=True))
    del wire["tags_everyone"]

    assert message_from_dict(wire).tags_everyone is False


def test_a_wire_value_that_is_not_true_reads_as_not_tagging_everyone():
    wire = message_to_dict(_tagged(everyone=False))
    for junk in ("true", 1, None):
        assert message_from_dict({**wire, "tags_everyone": junk}).tags_everyone is False


# ── the stored flag ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("stored", [None, "not json", "[]", "{}", '{"tags_everyone": "yes"}'])
def test_a_stored_envelope_without_a_readable_flag_is_unknown_never_false(stored):
    assert parse_tags_everyone(stored) is None


@pytest.mark.parametrize("everyone", [True, False])
def test_the_stored_envelope_keeps_its_raw_and_the_flag(everyone):
    message = _tagged(everyone=everyone)
    stored = json.loads(recorded_raw_json(message))

    assert parse_tags_everyone(recorded_raw_json(message)) is everyone
    assert {k: v for k, v in stored.items() if k != "tags_everyone"} == message.raw


def _row(raw_json: str) -> dict:
    return {
        "platform": "whatsapp", "conversation_id": "g1", "conversation_type": "group",
        "sender_id": "+85290000100", "sender_name": "Alice", "ts": 1, "body": "@all hi",
        "raw_json": raw_json, "media_json": None, "mentions_json": "[]",
        "platform_message_id": "m1",
    }


def test_an_eval_replay_of_a_recorded_tag_everyone_still_tags_everyone():
    """The replayed message is rebuilt from the stored row, so it must read the stored flag."""
    tagged = _tagged(everyone=True)
    plain = _tagged(everyone=False)

    assert _stored_message(_row(recorded_raw_json(tagged))).tags_everyone is True
    assert _stored_message(_row(recorded_raw_json(plain))).tags_everyone is False
    assert _stored_message(_row("{}")).tags_everyone is False


# ── reflection's addressing cue ──────────────────────────────────────────────


async def test_reflection_counts_tagging_everyone_as_addressing_her():
    cues = await message_graph_cues(None, _tagged(everyone=True), frozenset({"self-account-1"}))

    assert "addresses_nora" in cues


async def test_reflection_does_not_count_the_same_text_without_the_flag():
    cues = await message_graph_cues(None, _tagged(everyone=False), frozenset({"self-account-1"}))

    assert "addresses_nora" not in cues
