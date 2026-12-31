"""The unit a story lives in: its rooms' ids, its people, its policy, and what each says there as
the platform's bridge would hand it over."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from io import BytesIO
from typing import Any
from uuid import UUID

from PIL import Image

from nora.domain.lineage import PORTAL
from nora.domain.media import MediaRef
from nora.domain.models import NormalizedMessage, Quote
from nora.domain.observations import ArtifactPayload, Observation, SourceScope
from nora.ingest.exif import strip_exif
from nora.platform.bridge.envelope import Envelope, canonical_source_key
from nora.platform.bridge.rehydrate import message_to_dict, observation_to_dict
from nora.subject.story import NORA, Event, Room, Story, account_kind, given

#: It begins as a sound file does: Nora's web app tells one by its first bytes.
_VOICE = b"ID3\x04invented voice message\n"


def _digest(*parts: str) -> bytes:
    return hashlib.sha256("\x1f".join(parts).encode()).digest()


def _snowflake(*parts: str) -> str:
    """An id as Discord gives them, 18 digits."""
    return str(10**17 + int.from_bytes(_digest(*parts)[:8]) % (9 * 10**17))


def unit_name(story: Story) -> str:
    return story.name


def circle_id(story: Story) -> str:
    """The one Life360 circle of those in the story who share where they are."""
    return f"{story.name}-circle"


def phone_id(person: str) -> str:
    return f"{person}-phone"


def account_id(platform: str, account: str) -> str:
    """A person's id there as the platform gives it."""
    if platform == "discord" and not (account.isdecimal() and len(account) >= 17):
        return _snowflake(platform, account)
    return account


def address(story: Story, room: Room) -> tuple[str, str]:
    """Where a room is. A direct one is its person's room in Nora's own web app, whatever platform
    the story gives it: Nora keeps no private message of any other (`ingest.scope`)."""
    return (PORTAL, room.people[0]) if room.direct else (room.platform, room_id(story, room))


def room_id(story: Story, room: Room) -> str:
    """The platform's id of a group."""
    if room.platform == "discord":
        return f"{_snowflake(story.name, 'server')}/{_snowflake(story.name, room.key)}"
    if room.platform == "whatsapp":
        return f"{_snowflake(story.name, room.key)}@g.us"
    return base64.b64encode(_digest(story.name, room.key)).decode()


def own_account(story: Story, platform: str) -> str:
    """Nora's own account there, which no person of the story has."""
    if platform == "signal":
        return str(UUID(bytes=_digest(story.name, platform)[:16]))
    return _snowflake(story.name, platform, NORA)


def anchor_room(story: Story) -> Room:
    """Where a trial's subject stands: the first group, or the only room there is."""
    return next((room for room in story.rooms.values() if not room.direct),
                next(iter(story.rooms.values())))


def _toml(value: Any) -> str:
    # A JSON string, list or boolean is a TOML one too.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def identity_toml(story: Story) -> str:
    lines = []
    for person in story.people.values():
        lines += [f"[persons.{person.key}]", f"name = {_toml(person.name)}"]
        for platform, account in person.accounts.items():
            lines += [f"[[persons.{person.key}.{platform}]]",
                      f"{account_kind(platform, account)} = {_toml(account_id(platform, account))}"]
        if person.shares_location:
            lines += [f"[[persons.{person.key}.life360]]",
                      f"member_id = {_toml(phone_id(person.key))}",
                      f"circle_id = {_toml(circle_id(story))}"]
    return "\n".join(lines) + "\n"


def policy_toml(story: Story) -> str:
    """One unit with every room of the story. Nora may look at each and speak unasked: a story asks
    whether she does. Whereabouts may be told where somebody shares them."""
    direct = sorted({who for room in story.rooms.values() if room.direct for who in room.people})
    lines = ['default = "deny"', f"[units.{unit_name(story)}]", "primary = true"]
    if direct:
        lines += ["[dm]", f"persons = {_toml(direct)}"]
    home = next((room for room in story.rooms.values() if not room.direct), None)
    for room in story.rooms.values():
        if room.direct:
            continue
        members = [who for who in room.people if story.people[who].member]
        lines += ["[[conversations]]", f"platform = {_toml(room.platform)}",
                  f"id = {_toml(room_id(story, room))}", f"label = {_toml(room.title)}",
                  f"unit = {_toml(unit_name(story))}", f"persons = {_toml(members)}",
                  f"location = {_toml(bool(story.sharing))}",
                  f"home_room = {_toml(room is home)}", "ambient = true", "proactive = true"]
    return "\n".join(lines) + "\n"


def platforms(story: Story) -> frozenset[str]:
    return frozenset(room.platform for room in story.rooms.values())


def picture_bytes(event: Event) -> bytes:
    """The bytes the bridge holds: the story's file, or a small picture made of the description."""
    if event.file is not None:
        return event.file
    pixels = b"".join(_digest(given(event.description), str(row)) for row in range(6))
    out = BytesIO()
    Image.frombytes("RGB", (8, 8), pixels).save(out, format="PNG")
    return out.getvalue()


def held_picture(event: Event) -> tuple[str, bytes]:
    """A picture as Nora keeps it, and the digest she knows it by."""
    data = strip_exif(picture_bytes(event), "image/png")
    return hashlib.sha256(data).hexdigest(), data


def voice_bytes(event: Event) -> bytes:
    return _VOICE + event.id.encode()


def bridge_files(story: Story) -> dict[str, bytes]:
    """What the bridges hold for Nora to fetch, by its key."""
    return {event.id: picture_bytes(event) if event.kind == "picture" else voice_bytes(event)
            for event in story.said if event.kind == "picture" or event.voice is not None}


def heard(story: Story, audio: bytes) -> str | None:
    """The words of the voice message that a request to be transcribed carries."""
    _, found, rest = audio.partition(_VOICE)
    event = story.by_id.get(rest.split(b"\r\n", 1)[0].decode(errors="replace")) if found else None
    return event.voice if event is not None else None


def body(event: Event) -> str:
    """The text as typed; a link nobody typed stands on a line of its own."""
    if event.link is None or event.link[0] in event.text:
        return event.text
    return f"{event.text}\n{event.link[0]}".lstrip("\n")


def _media(event: Event) -> tuple[MediaRef, ...]:
    if event.kind == "picture":
        return (MediaRef(platform_id=event.id, media_type="image/png"),)
    if event.voice is not None:
        return (MediaRef(platform_id=event.id, media_type="audio/ogg", voice_note=True),)
    return ()


def envelope(
    story: Story, event: Event, *, own: Mapping[str, str], accounts: Mapping[str, str],
) -> Envelope:
    """`own` and `accounts`: by platform, Nora's id there and the key of the account that reads."""
    room = story.rooms[given(event.room)]
    platform, where = address(story, room)

    def account(who: str) -> str:
        if who == NORA:
            return own[platform]
        return account_id(platform, story.people[who].accounts[platform])

    quoted = story.by_id[event.quotes] if event.quotes is not None else None
    sender, stamp = account(event.who), event.stamp_ms
    message = NormalizedMessage(
        platform, where, "group", sender, story.people[event.who].name, stamp, body(event), {},
        message_id=str(stamp), mentions=frozenset(map(account, event.mentions)),
        quote=None if quoted is None else Quote(
            account(quoted.who), body(quoted), quoted.stamp_ms),
        media=_media(event), typed_words=event.who != NORA and bool(event.text))
    reader = accounts[platform]
    preview = None if event.link is None else Observation(
        object_kind="artifact", scope=SourceScope(platform, reader, where),
        object_ref=f"preview:{sender}:{stamp}:0", operation="create",
        payload=ArtifactPayload(
            artifact_kind="link_preview", custody="declared", preview=True,
            metadata={"url": event.link[0], "title": event.link[1]}),
        target_author_id=sender, occurred_ms=stamp, received_ms=stamp, time_quality="upstream")
    return Envelope(
        platform=platform, account_key=reader, kind="message",
        source_key=canonical_source_key(platform, reader, where, "message", f"{sender}:{stamp}"),
        event_id=f"story-{event.id}", conversation_id=where, conversation_type="group",
        sender_id=sender, sender_name=story.people[event.who].name, sent_ms=stamp,
        received_ms=stamp, queued_ms=stamp, time_quality="upstream",
        message=message_to_dict(message), admission_rev=1,
        observation=None if preview is None else observation_to_dict(preview))
