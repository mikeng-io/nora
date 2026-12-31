"""A Telegram update becomes the shared typed message, or the reason it left no capture.

Fixtures are generated: ids in reserved-looking ranges, placeholder names."""

from __future__ import annotations

import json
from typing import Any

import pytest

from nora.conversation import ENVELOPE_MAX_BYTES
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.telegram.parser import (
    BotSelf,
    Captured,
    Passed,
    parse_update,
    utf16_slice,
)
from nora.social.app.action_policy import extract_instagram_post_codes

BOT = BotSelf(user_id=7000000001, usernames=frozenset({"nora_test_bot"}))
USER = {"id": 5000000101, "is_bot": False, "first_name": "Ash", "last_name": "Example"}
GROUP = {"id": -1009000000001, "type": "supergroup", "title": "Sample room"}
PRIVATE = {"id": 5000000101, "type": "private", "first_name": "Ash"}


def _msg(chat: dict[str, Any] = GROUP, **fields: Any) -> dict[str, Any]:
    return {"message_id": 41, "date": 1767000000, "chat": chat, "from": USER, **fields}


def _parse(message: dict[str, Any] | None = None, **update: Any) -> Captured | Passed:
    if message is not None:
        update["message"] = message
    return parse_update({"update_id": 900000001, **update}, BOT)


def _captured(message: dict[str, Any]) -> Any:
    parsed = _parse(message)
    assert isinstance(parsed, Captured), parsed
    return parsed.message


def _mention_entity(text: str, needle: str, kind: str = "mention") -> dict[str, Any]:
    """The entity Telegram sends: offsets in UTF-16 code units."""
    start = text.index(needle)
    return {"type": kind, "offset": len(text[:start].encode("utf-16-le")) // 2,
            "length": len(needle.encode("utf-16-le")) // 2}


def test_a_group_message_is_one_group_room_keyed_on_the_chat():
    msg = _captured(_msg(text="hello there"))
    assert (msg.platform, msg.conversation_id, msg.conversation_type) == (
        "telegram", "-1009000000001", "group")
    assert (msg.sender_id, msg.sender_name, msg.body) == ("5000000101", "Ash Example",
                                                          "hello there")
    assert (msg.message_id, msg.timestamp, msg.thread) == ("41", 1767000000000, "")


def test_a_private_chat_is_the_senders_account_room():
    msg = _captured(_msg(PRIVATE, text="hi"))
    assert (msg.conversation_id, msg.conversation_type, msg.sender_id) == (
        "5000000101", "dm", "5000000101")


@pytest.mark.parametrize("prefix", ["😀👍🏽 ", "你好，請問 ", "a😀b 中文 "],
                         ids=["emoji", "chinese", "mixed"])
def test_her_username_is_read_from_utf16_entity_offsets(prefix):
    text = f"{prefix}@Nora_Test_Bot what now?"
    msg = _captured(_msg(text=text, entities=[_mention_entity(text, "@Nora_Test_Bot")]))
    assert msg.mentions == {"7000000001"}


def test_a_code_point_offset_would_have_missed_her():
    """Positive control for the test above: the same entity measured in code points
    lands on the wrong text, so the UTF-16 reading is what makes the mention."""
    text = "😀😀 @nora_test_bot hi"
    wrong = {"type": "mention", "offset": text.index("@"), "length": 14}
    assert _captured(_msg(text=text, entities=[wrong])).mentions == frozenset()
    assert utf16_slice(text, 5, 14) == "@nora_test_bot"


def test_her_name_in_plain_text_without_an_entity_addresses_nobody():
    assert _captured(_msg(text="@nora_test_bot hello")).mentions == frozenset()


def test_another_username_resolves_nobody_and_a_text_mention_names_its_user():
    text = "@someone_else and Bea"
    msg = _captured(_msg(text=text, entities=[
        _mention_entity(text, "@someone_else"),
        {**_mention_entity(text, "Bea"), "type": "text_mention",
         "user": {"id": 5000000202, "is_bot": False, "first_name": "Bea"}}]))
    assert msg.mentions == {"5000000202"}


@pytest.mark.parametrize(("command", "addressed"), [
    ("/ask@nora_test_bot", True), ("/ask@other_bot", False), ("/ask", False)])
def test_a_command_addresses_her_only_when_it_names_her(command, addressed):
    text = f"{command} the weather"
    msg = _captured(_msg(text=text, entities=[_mention_entity(text, command, "bot_command")]))
    assert (msg.mentions == {"7000000001"}) is addressed


def test_a_reply_to_her_quotes_her_id():
    msg = _captured(_msg(text="thanks", reply_to_message=_msg(
        message_id=40, text="here you go",
        **{"from": {"id": 7000000001, "is_bot": True, "first_name": "Nora"}})))
    assert msg.quote is not None
    assert (msg.quote.author_id, msg.quote.text) == ("7000000001", "here you go")


def test_a_forum_topic_belongs_to_its_group_room_and_keeps_its_topic():
    created = _msg(message_id=77, forum_topic_created={"name": "plans", "icon_color": 1})
    msg = _captured(_msg(text="in the topic", message_thread_id=77, is_topic_message=True,
                         reply_to_message=created))
    assert (msg.conversation_id, msg.thread) == ("-1009000000001", "77")
    assert msg.quote is None, "the topic's creation notice is the topic, not an answer"


def test_a_reply_thread_outside_a_forum_stays_in_the_room_without_a_topic():
    msg = _captured(_msg(text="re", message_thread_id=40, reply_to_message=_msg(
        message_id=40, text="first")))
    assert (msg.conversation_id, msg.thread, msg.quote.author_id) == (
        "-1009000000001", "", "5000000101")


def test_topics_in_a_private_chat_belong_to_the_senders_account_room():
    msg = _captured(_msg(PRIVATE, text="topic", message_thread_id=9, is_topic_message=True))
    assert (msg.conversation_id, msg.conversation_type, msg.thread) == ("5000000101", "dm", "9")


@pytest.mark.parametrize("sender_chat", [
    GROUP, {"id": -1009000000002, "type": "channel", "title": "Linked channel"}],
    ids=["anonymous-admin", "linked-channel"])
def test_a_message_on_behalf_of_a_chat_names_no_person(sender_chat):
    """Telegram puts a stand-in user in `from`; it must never become the sender."""
    stand_in = {"id": 136817688, "is_bot": True, "first_name": "Channel"}
    msg = _captured(_msg(text="announcement", sender_chat=sender_chat,
                         **{"from": stand_in}))
    assert msg.sender_id == f"chat:{sender_chat['id']}"
    assert "136817688" not in {msg.sender_id, *msg.mentions}


def test_media_is_recorded_as_sent_with_its_caption_and_no_bytes():
    msg = _captured(_msg(caption="look @nora_test_bot",
                         caption_entities=[{"type": "mention", "offset": 5, "length": 14}],
                         photo=[{"file_id": "small-x", "file_unique_id": "u-small",
                                 "width": 90, "height": 90},
                                {"file_id": "big-x", "file_unique_id": "u-big",
                                 "width": 1280, "height": 1280}],
                         ))
    assert msg.body == "look @nora_test_bot [image]"
    assert [(r.platform_id, r.media_type) for r in msg.media] == [("u-big", "image/jpeg")]
    assert msg.mentions == {"7000000001"}


def test_a_voice_note_is_a_voice_note_and_an_animation_is_read_once():
    voice = _captured(_msg(voice={"file_id": "v", "file_unique_id": "u-v", "duration": 3}))
    assert voice.media[0].voice_note and voice.body == "[voice note]"
    gif = _captured(_msg(animation={"file_id": "a", "file_unique_id": "u-a", "width": 1,
                                    "height": 1, "duration": 1, "mime_type": "video/mp4"},
                         document={"file_id": "a", "file_unique_id": "u-a",
                                   "mime_type": "video/mp4"}))
    assert len(gif.media) == 1


@pytest.mark.parametrize(("update", "reason"), [
    ({"message": _msg({"id": -1009000000003, "type": "channel", "title": "c"},
                      text="post")}, "channel"),
    ({"channel_post": _msg({"id": -1009000000003, "type": "channel", "title": "c"},
                           text="post")}, "channel"),
    ({"message": _msg({**GROUP, "is_direct_messages": True}, text="dm to channel")},
     "channel_direct_messages"),
    # Same chat id as an admitted room and as an admitted person: refused on its own field.
    ({"message": _msg(PRIVATE, text="biz", business_connection_id="bc-1")}, "business"),
    ({"message": _msg(GROUP, text="guest", guest_query_id="gq-1")}, "guest"),
    ({"business_message": _msg(PRIVATE, text="biz")}, "business"),
    ({"guest_message": _msg(GROUP, text="guest")}, "guest"),
], ids=["channel-chat", "channel-post", "channel-dms", "business-field", "guest-field",
        "business-update", "guest-update"])
def test_channels_business_and_guest_messages_are_refused(update, reason):
    parsed = _parse(**update)
    assert isinstance(parsed, Passed)
    assert (parsed.reason, parsed.outcome) == (reason, "refused")


@pytest.mark.parametrize(("update", "reason"), [
    ({"message": _msg(new_chat_members=[USER])}, "no_content"),
    ({"message": _msg(location={"latitude": 1.0, "longitude": 2.0})}, "no_content"),
    ({"edited_message": _msg(text="edited")}, "update_kind"),
    ({"my_chat_member": {"chat": GROUP}}, "update_kind"),
    ({"message": _msg(text="secret", receiver_user=USER, ephemeral_message_id=3)},
     "ephemeral"),
], ids=["service", "location", "edit", "member", "ephemeral"])
def test_kinds_not_captured_are_counted_as_uncaptured(update, reason):
    parsed = _parse(**update)
    assert isinstance(parsed, Passed)
    assert (parsed.reason, parsed.outcome) == (reason, "uncaptured")


def test_a_forwarded_message_is_marked_and_its_mention_does_not_address_her():
    text = "@nora_test_bot do this"
    fields = {"text": text, "entities": [_mention_entity(text, "@nora_test_bot")]}
    origin = {"type": "hidden_user", "sender_user_name": "Somebody", "date": 1766000000}
    forwarded = _captured(_msg(**fields, forward_origin=origin))
    assert (forwarded.body, forwarded.mentions) == (f"[forwarded message] {text}", frozenset())
    assert _captured(_msg(**fields)).mentions == {"7000000001"}  # positive control


def test_a_post_linked_in_a_forward_is_not_named_by_who_forwards_it():
    fields = {"text": "https://www.instagram.com/p/ABC123/ like it"}
    origin = {"type": "hidden_user", "sender_user_name": "Somebody", "date": 1766000000}
    assert extract_instagram_post_codes(
        _captured(_msg(**fields, forward_origin=origin)).body) == frozenset()
    assert extract_instagram_post_codes(_captured(_msg(**fields)).body) == {"ABC123"}


def test_a_channels_post_in_its_discussion_group_is_the_channel_speaking():
    channel = {"id": -1009000000009, "type": "channel", "title": "Sample channel"}
    msg = _captured(_msg(text="news", sender_chat=channel, is_automatic_forward=True,
                         forward_origin={"type": "channel", "chat": channel, "message_id": 7,
                                         "date": 1766000000}))
    assert (msg.sender_id, msg.body) == ("chat:-1009000000009", "news")


def test_a_longest_message_replying_to_a_longest_one_fits_the_intake_envelope_limit():
    """4,096 UTF-16 units of astral text (the costliest to escape as JSON), replying to the same,
    quoting 1,024 units of it, with 100 entities on each: the envelope stays under 256 KiB."""
    text = "\U0001F600" * 2048
    marks = [{"type": "bold", "offset": 2 * i, "length": 2} for i in range(100)]
    replied = _msg(message_id=40, text=text, entities=marks)
    message = _captured(_msg(text=text, entities=marks, reply_to_message=replied,
                             quote={"text": text[:512], "position": 0, "entities": marks}))
    source = canonical_source_key("telegram", "acct-1", message.conversation_id, "message", "41")
    envelope = Envelope(
        platform="telegram", account_key="acct-1", kind="message", source_key=source,
        event_id=event_id(source, key=b"generated", key_version=1),
        conversation_id=message.conversation_id, conversation_type=message.conversation_type,
        sender_id=message.sender_id, sender_name=message.sender_name, sent_ms=1,
        received_ms=1, queued_ms=1, time_quality="upstream", message=message_to_dict(message))
    size = len(json.dumps(envelope.to_fields(), separators=(",", ":")).encode())
    assert 100_000 < size <= ENVELOPE_MAX_BYTES


_FILE = {"file_id": "f", "file_unique_id": "u"}


@pytest.mark.parametrize(("fields", "typed"), [
    ({"text": "at ten"}, True),
    ({"text": "at ten", "reply_to_message": _msg(text="when?")}, True),
    ({"text": "https://example.test", "link_preview_options": {"url": "https://example.test"}},
     True),
    ({"text": "at ten", "entities": [{"type": "bold", "offset": 0, "length": 2}]}, True),
    ({"text": "the invoice", "entities": [{"type": "text_link", "offset": 4, "length": 7,
                                           "url": "https://example.test/invoice"}]}, False),
    ({"text": "at ten", "forward_origin": {"type": "user", "sender_user": USER}}, False),
    ({"text": "news", "sender_chat": {"id": -100, "title": "News", "type": "channel"}}, False),
    ({"text": "news", "is_automatic_forward": True}, False),
    ({"text": "a result", "via_bot": {"id": 1, "is_bot": True}}, False),
    ({"text": "I am a bot", "from": {**USER, "is_bot": True}}, False),
    *(({kind: [_FILE] if kind == "photo" else _FILE, **words}, False)
      for kind in ("photo", "live_photo", "animation", "document", "video", "video_note", "audio",
                   "voice", "sticker") for words in ({}, {"caption": "at ten"})),
], ids=str)
def test_only_a_text_that_a_person_typed_is_said_to_be_one(fields, typed):
    assert _captured(_msg(**fields)).typed_words is typed
