"""`nora.platform.instagram.parser.parse_event` against the wire shapes of the transport contract.

The event bodies here are the contract's own, field for field — including the
five inbound media shapes and the `kind` discriminator — so a drift between
this suite and the bridge is a contract failure rather than a judgment call.
"""

from __future__ import annotations

from nora.domain.models import EditTarget
from nora.platform.instagram.parser import parse_event

ROOM = "1183780976338188"
SENDER_FBID = "186217604552756"
NORA_FBID = "18247361241432477"


def _event(**over) -> dict:
    """One inbound `kind: "message"` event, exactly the wire shape."""
    base = {
        "kind": "message",
        "room_id": ROOM,
        "message_id": "mid.$gAASG4nvQLWim9MCLrWgw3tChgAAq",
        "sender": {"fbid": SENDER_FBID, "igid": "246967358", "username": "example_handle"},
        "from_me": False,
        "timestamp_ms": 1789985625166,
        "text": "hello",
        "mentions": [],
        "reply_to": None,
        "media": None,
    }
    base.update(over)
    return base


# --- what is ingested --------------------------------------------------------


def test_a_plain_group_message_normalizes():
    msg = parse_event(_event())

    assert msg is not None
    assert msg.platform == "instagram"
    assert msg.conversation_id == ROOM
    assert msg.conversation_type == "group"
    assert msg.sender_id == SENDER_FBID
    assert msg.timestamp == 1789985625166
    assert msg.body == "hello"
    assert msg.message_id == "mid.$gAASG4nvQLWim9MCLrWgw3tChgAAq"


def test_the_sender_id_is_the_FBID_never_the_igid_or_the_username():
    """Asserted directly: the igid is the id a reader
    reaches for and it matches nothing a mention carries."""
    msg = parse_event(_event())

    assert msg is not None
    assert msg.sender_id == SENDER_FBID
    assert msg.sender_id != "246967358"
    assert msg.sender_id != "example_handle"


def test_the_username_rides_as_a_DISPLAY_name_only():
    msg = parse_event(_event())

    assert msg is not None
    assert msg.sender_name == "example_handle"
    # And it is nowhere any matching happens.
    assert "example_handle" not in msg.mentions
    assert msg.sender_id != msg.sender_name


def test_the_platform_message_id_is_carried_because_react_addresses_by_it():
    msg = parse_event(_event())

    assert msg is not None
    assert msg.message_id.startswith("mid.$")


# --- what is dropped ---------------------------------------------------------


def test_a_non_message_kind_is_dropped():
    """`kind`, not WhatsApp's `type`. The parser stays total on its own even
    though the listener swallows two of these. `edit`, `reaction` and `unsend` are not in the list:
    they parse as an edit and touches, pinned below and at the end of this file."""
    for kind in ("heartbeat", "dropped", "typing"):
        assert parse_event(_event(kind=kind)) is None


def test_an_edit_names_its_target_and_no_sender():
    """The bridge's edit delta carries the target `message_id`, the new text
    and a timestamp, and NO sender (`from_me` is null by contract). So the
    edit names what it changes and leaves `sender_id` empty for ingest to take
    from the message it edits — never the `sender` block a message would
    carry, which an edit event does not have."""
    msg = parse_event({
        "kind": "edit", "room_id": "1183780976338188", "message_id": "mid.$m",
        "text": "fixed", "timestamp_ms": 1_700_000_000_500, "from_me": None,
    })
    assert msg is not None
    # The delta carries no mentions, so none are claimed.
    assert msg.edit_of == EditTarget(message_id="mid.$m", mentions_known=False)
    assert msg.body == "fixed"
    assert msg.sender_id == ""
    assert msg.timestamp == 1_700_000_000_500


def test_an_edit_without_a_timestamp_is_stamped_on_arrival_not_zero():
    """Zero would sort before every other edit and render no `edited` age."""
    msg = parse_event({
        "kind": "edit", "room_id": "1183780976338188", "message_id": "mid.$m",
        "text": "fixed", "from_me": None,
    })
    assert msg is not None and msg.timestamp > 1_700_000_000_000


def test_an_edit_naming_no_target_is_dropped():
    assert parse_event({
        "kind": "edit", "room_id": "1183780976338188", "message_id": "",
        "text": "fixed", "from_me": None,
    }) is None


def test_our_own_echo_is_dropped():
    """R-12's first pass. `from_me` is STRUCTURAL here — the bridge compares
    against `GetOwnFBID()` — so the adapter never infers its own echo from a
    config value."""
    assert parse_event(_event(from_me=True)) is None


def test_a_turn_with_neither_text_nor_media_is_dropped():
    """Which is also how the system deltas leave without a special case: an
    `ADD_PARTICIPANT_XMAT` arrives as an ordinary message carrying nothing."""
    assert parse_event(_event(text="", media=None, content_type="ADD_PARTICIPANT_XMAT")) is None


def test_an_event_with_no_room_id_is_dropped():
    assert parse_event(_event(room_id="")) is None
    assert parse_event(_event(room_id=None)) is None


def test_a_malformed_event_is_skipped_rather_than_raised():
    """A bad turn must never kill the stream behind it."""
    assert parse_event({"kind": "message", "room_id": ROOM, "sender": "not-a-dict"}) is None
    assert parse_event({}) is None


# --- mentions ----------------------------------------------------------------


def test_a_mention_of_nora_lands_as_her_fbid():
    msg = parse_event(_event(
        text="@not_____nora hi",
        mentions=[{"fbid": NORA_FBID, "offset": 0, "length": 13, "range_type": "PROFILE"}],
    ))

    assert msg is not None
    assert msg.mentions == frozenset({NORA_FBID})


def test_a_mention_of_SOMEBODY_ELSE_is_carried_and_is_not_nora():
    """Two messages seconds apart in one room, one tagging Nora and one tagging another member, are
    discriminated by the fbid alone."""
    msg = parse_event(_event(
        text="@example_handle GH",
        mentions=[{"fbid": SENDER_FBID, "offset": 0, "length": 15, "range_type": "PROFILE"}],
    ))

    assert msg is not None
    assert msg.mentions == frozenset({SENDER_FBID})
    assert NORA_FBID not in msg.mentions


def test_an_EVERYONE_mention_does_not_put_a_room_id_in_the_person_set():
    """A `THREAD` range's `fbid` is the CHAT's id. Admitting it would make a
    room id a matchable person-shaped value."""
    msg = parse_event(_event(
        text="@everyone",
        mentions=[{"fbid": ROOM, "offset": 0, "length": 9, "range_type": "THREAD"}],
    ))

    assert msg is not None
    assert msg.mentions == frozenset()


def test_a_mention_with_no_range_type_is_still_a_mention():
    """The field is `omitempty`; refusing an absent one would drop real tags."""
    msg = parse_event(_event(mentions=[{"fbid": NORA_FBID, "offset": 0, "length": 13}]))

    assert msg is not None
    assert msg.mentions == frozenset({NORA_FBID})


def test_mentions_that_are_not_a_list_degrade_to_empty():
    msg = parse_event(_event(mentions=None))

    assert msg is not None
    assert msg.mentions == frozenset()


# --- replies -----------------------------------------------------------------


def test_a_reply_carries_its_parents_author_and_timestamp():
    msg = parse_event(_event(reply_to={
        "message_id": "mid.$parent", "sender_fbid": NORA_FBID,
        "timestamp_ms": 1789985600000, "text": "the parent",
    }))

    assert msg is not None
    assert msg.quote is not None
    assert msg.quote.author_id == NORA_FBID
    assert msg.quote.text == "the parent"
    assert msg.quote.quoted_ts == 1789985600000


def test_a_reply_whose_parent_body_is_gone_keeps_the_RELATION():
    """`replyOf` reports the relation even when the delta carried only the id
    — the same honest degradation WhatsApp takes on an aged-out quote. The
    reply survives; the parent pointer does not, and a `by_ts` lookup misses
    on 0 rather than rendering a wrong parent."""
    msg = parse_event(_event(reply_to={"message_id": "mid.$parent"}))

    assert msg is not None
    assert msg.quote is not None
    assert msg.quote.quoted_ts == 0
    assert msg.quote.text == ""


def test_no_reply_is_no_quote():
    msg = parse_event(_event(reply_to=None))

    assert msg is not None
    assert msg.quote is None


# --- media: the five inbound shapes ------------------------------------------


def test_an_image_renders_a_placeholder_after_the_text():
    msg = parse_event(_event(text="look", media={
        "kind": "image", "url": "https://cdn.example/x.jpg",
        "attachment_fbid": "970288316113989", "width": 720, "height": 960,
    }))

    assert msg is not None
    assert msg.body == "look [image]"
    assert len(msg.media) == 1


def test_a_media_only_turn_survives_as_a_bare_placeholder():
    msg = parse_event(_event(text="", media={"kind": "video", "url": "https://cdn/x"}))

    assert msg is not None
    assert msg.body == "[video]"


def test_an_animated_sticker_is_labelled_a_STICKER_not_an_image():
    """`animated` is the GIF/sticker shape, and `nora.domain.media` already
    has a `sticker` axis for "an image that is pack art rather than somebody's
    photograph"."""
    msg = parse_event(_event(text="", media={"kind": "animated", "url": "https://cdn/x.mp4"}))

    assert msg is not None
    assert msg.body == "[sticker]"
    assert msg.media[0].sticker is True


def test_audio_is_NOT_claimed_to_be_a_voice_note():
    """Instagram does not distinguish a shared song from somebody speaking,
    and calling a song a voice note puts words in a member's mouth."""
    msg = parse_event(_event(text="", media={"kind": "audio", "url": "https://cdn/x.m4a"}))

    assert msg is not None
    assert msg.body == "[audio]"
    assert msg.media[0].voice_note is False


def test_view_once_media_says_something_arrived_and_claims_nothing_about_it():
    """`RAVEN_*` with `attachment: null` carries no kind and no bytes — v1
    does not fetch, because on Instagram fetching IS viewing and is visible to
    the sender. So the turn must still say a thing arrived, and must not name
    a kind it never saw."""
    msg = parse_event(_event(text="", media={
        "kind": "one_time", "url": None, "one_time": True, "view_mode": 0,
    }))

    assert msg is not None
    assert msg.body == "[file]"
    assert msg.media[0].media_type == ""


def test_media_carries_the_cdn_url_as_its_fetch_token():
    """A token is recorded for every image: without one the image would be a bare `[image]` with no
    handle and no code she could read. The bridge has no media-fetch route, which is not the same as
    there being nothing to fetch:
    `media.url` is directly fetchable and `InstagramMediaSource` resolves it.
    `attachment_fbid` is Instagram's own id for the stored attachment."""
    msg = parse_event(_event(media={
        "kind": "image",
        "url": "https://scontent.fhkg3-1.fna.fbcdn.net/v/t51.2885-15/x.jpg?oh=00_AF",
        "attachment_fbid": "970288316113989",
    }))

    assert msg is not None
    url = "https://scontent.fhkg3-1.fna.fbcdn.net/v/t51.2885-15/x.jpg?oh=00_AF"
    assert msg.media[0].fetch_token == f"attachment:{url}"
    assert msg.media[0].platform_id == "970288316113989"


def test_one_time_media_gets_no_token_because_it_carries_no_url():
    """`RAVEN_*` arrives with `attachment: null` and the bridge emits
    `url: null` for it. Fetching view-once media IS viewing it and is visible
    to the sender, so the ref must stay unfetchable — this is the decision,
    not a gap to close later."""
    msg = parse_event(_event(text="", media={
        "kind": "one_time", "url": None, "one_time": True, "view_mode": 0,
    }))

    assert msg is not None
    assert msg.media[0].fetch_token == ""
    assert msg.media[0].platform_id == ""


# --- conversation_type: the field the wire cannot ground ---------------------


# --- shared reels and posts (the bridge's `shared` object) --------------------
#
# The failure these cover is the invisible one: a shared reel (`MessageContentXMA`) with no handling
# produces no text and no media, and `parse_event` would drop the turn for having neither. Nora
# would not fail to READ the reel — she would never learn one had been posted.
#
# The rendered line is the FREE depth: the kind, the author and the link are already in the delta,
# so a room where people share reels all day costs nothing extra to follow. The caption is rendered
# when a delta carries one. Only a direct question about one post reaches for the thumbnail or the
# video.


# --- the kind and the link, read off `target_url` --------
#
# A shared reel and a shared story each carry only `author`, `target_url` and `typename`, and
# `typename` is the SAME string for both. The
# url's PATH is the only field that tells a reel from a story, and its QUERY
# carries tracking flags plus, on a story, `reel_owner_id`: the owner's igid.
# Every value below is synthetic.

OWNER_IGID = "4242424242"
STORY_PK = "3000000000000000001"
REEL_URL = (
    "https://www.instagram.com/reel/SynthReel01/"
    "?id=5151515151&halc_post_trigger_flags=1&is_clips_ad=0&utm_source=ig_web"
)
STORY_URL = (
    f"https://www.instagram.com/stories/some.account/{STORY_PK}"
    f"?reel_id=5151515151&reel_owner_id={OWNER_IGID}&utm_source=ig_story_item_share"
)
POST_URL = "https://www.instagram.com/p/SynthPost_2/?igsh=c3ludGhldGlj"
# A typename that appears on BOTH kinds.
TYPENAME = "SlideMessagePortraitXMA"
# A story link whose user segment is not the author: the kind renders, the
# link does not, so it is the realistic shape of a share with no link.
UNLINKED_STORY_URL = f"https://www.instagram.com/stories/other.account/{STORY_PK}"


def _shared(url: object, **extra) -> dict:
    return {"author": "some.account", "target_url": url, "typename": TYPENAME, **extra}


# --- the thumbnail is read on demand, never at ingest --------------------------


# --- a share with a link carries no picture ------------
#
# With `[shared reel by @x <link>] [cover image <handle>]` in the line, asked what was in the reel,
# she would call `media_fetch` on the handle, get a real reading of one frame, and answer from it.
# A handle in the line is a call that SUCCEEDS, and success ends the turn. So a share whose link
# validated carries no handle, no `MediaRef`, and nothing for custody; only the link is left to
# open.


# --- a LINKED share's caption is its opening in the line
#
# A shared post whose line carries its whole ~1,000 character caption lets the model answer from the

# line with no tool called; with the caption cut to its first sentence and `…` it reaches for the
# post. The full caption is `social_fetch`'s to return, which
# is why only a share WITH a link is cut. Every caption below is synthetic.

POST_LINK = "https://www.instagram.com/p/SynthPost_2/"

#: One long caption in the shape of the live one: several sentences, a
#: newline, hashtags, emoji. About a thousand characters.
LONG_CAPTION = (
    "Our autumn menu starts this Friday at the harbour kitchen. "
    + "Every dish is built around one ingredient from the morning market, "
      "and the list changes whenever the boats bring something new. " * 7
    + "\nBook ahead, tables go fast! 🍂🦀 #autumnmenu #harbourkitchen"
)
FIRST_SENTENCE = "Our autumn menu starts this Friday at the harbour kitchen."

ZWJ = chr(0x200D)
#: A family emoji: five code points, two of them joiners.
FAMILY = "👨" + ZWJ + "👩" + ZWJ + "👧"
#: A flag: two regional indicators, meaningless apart.
FLAG = "🇭🇰"


def _caption_of(caption: str) -> str:
    """The caption as the line renders it, for a linked post."""
    body = parse_event(_event(text="", shared=_shared(POST_URL, caption=caption))).body
    head = f"[shared post by @some.account {POST_LINK} — "
    assert body.startswith(head) and body.endswith("]"), body
    return body[len(head):-1]


# --- reactions and unsends ---------
