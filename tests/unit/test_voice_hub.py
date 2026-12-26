"""One session for each server: found again after a restart of either side, never made where nobody
asked for one, and a reply said on the connection it was meant for or not at all."""

from __future__ import annotations

import logging

import pytest

from nora.infra.voice.http_controller import (
    VoiceControllerClient,
    VoiceControllerRefused,
    VoiceControllerUnavailable,
)
from nora.infra.voice.hub import Spoken, VoiceControllerHub
from tests.voice_worlds import GUILD, OWNER_CREDENTIAL, ROOM, FakeVoiceController, served

OTHER_ROOM = "333333333333333333"


@pytest.fixture
async def world():
    fake = FakeVoiceController()
    async with served(fake.app()) as address:
        yield fake, VoiceControllerHub({GUILD: VoiceControllerClient(
            address, OWNER_CREDENTIAL, attempt_seconds=5.0, request_seconds=3.0)})


async def test_joining_again_in_the_same_room_is_the_same_session(world):
    fake, hub = world

    first, second = await hub.join(GUILD, ROOM), await hub.join(GUILD, ROOM)

    assert first is second
    assert len(fake.did("join")) == 1
    assert (hub.generation_for(GUILD), hub.channel_for(GUILD)) == (fake.run, ROOM)


async def test_a_connection_in_another_room_is_refused_whoever_made_it(world):
    fake, hub = world
    fake.room = OTHER_ROOM

    with pytest.raises(VoiceControllerRefused) as refused:
        await hub.join(GUILD, ROOM)
    assert refused.value.reason == "connected_elsewhere"
    assert hub.session_for(GUILD) is None

    await hub.join(GUILD, OTHER_ROOM)
    with pytest.raises(VoiceControllerRefused):
        await hub.join(GUILD, ROOM)
    assert hub.channel_for(GUILD) == OTHER_ROOM
    assert fake.did("join") == []


async def test_a_join_whose_answer_was_lost_is_one_connection(world):
    fake, hub = world
    fake.loses = 1

    await hub.join(GUILD, ROOM)

    assert len(fake.did("join")) == 1
    assert hub.channel_for(GUILD) == ROOM


async def test_a_join_that_failed_leaves_no_session(world):
    fake, hub = world
    fake.join_fails = True

    with pytest.raises(VoiceControllerRefused):
        await hub.join(GUILD, ROOM)

    assert hub.session_for(GUILD) is None


async def test_a_server_without_a_controller_cannot_be_joined(world):
    _, hub = world

    assert hub.guild_ids == {GUILD}
    with pytest.raises(VoiceControllerUnavailable, match="no audio-controller"):
        await hub.join("444444444444444444", ROOM)


async def test_a_session_whose_connection_is_gone_is_a_ghost_and_is_joined_anew(world):
    fake, hub = world
    await hub.join(GUILD, ROOM)
    fake.restart(connected=False)

    assert await hub.checked(GUILD) is None
    await hub.join(GUILD, OTHER_ROOM)

    assert hub.channel_for(GUILD) == OTHER_ROOM


async def test_a_controller_that_does_not_answer_ends_no_session(world):
    _, hub = world
    session = await hub.join(GUILD, ROOM)
    hub._clients[GUILD]._base_url = "http://127.0.0.1:1"

    assert await hub.checked(GUILD) is session


async def test_a_reply_is_said_and_without_a_session_it_is_not(world):
    fake, hub = world

    assert await hub.stream_speech(GUILD, b"mp3", "audio/mpeg") is Spoken.NOT_SAID
    await hub.join(GUILD, ROOM)
    assert await hub.stream_speech(GUILD, b"mp3", "audio/mpeg") is Spoken.SAID

    (said,) = fake.did("say")
    assert (said.audio, said.media_type) == ("bXAz", "audio/mpeg")


async def test_a_reply_for_an_ended_connection_is_not_said_and_the_next_one_is(world):
    fake, hub = world
    await hub.join(GUILD, ROOM)
    fake.restart()

    assert await hub.stream_speech(GUILD, b"first", "audio/mpeg") is Spoken.NOT_SAID
    assert await hub.stream_speech(GUILD, b"next", "audio/mpeg") is Spoken.SAID
    assert len(fake.did("say")) == 1


async def test_a_reply_whose_every_answer_is_lost_may_have_been_said(world):
    fake, hub = world
    await hub.join(GUILD, ROOM)
    fake.loses = 1000

    assert await hub.stream_speech(GUILD, b"mp3", "audio/mpeg") is Spoken.UNKNOWN
    assert len(fake.did("say")) == 1


async def test_leaving_ends_the_connection_and_forgets_it_even_when_it_failed(world):
    fake, hub = world
    assert await hub.exit(GUILD) is False

    await hub.join(GUILD, ROOM)
    assert await hub.exit(GUILD) is True
    assert (fake.room, hub.session_for(GUILD)) == (None, None)

    await hub.join(GUILD, ROOM)
    hub._clients[GUILD]._base_url = "http://127.0.0.1:1"
    assert await hub.exit(GUILD) is False
    assert hub.session_for(GUILD) is None


async def test_a_start_takes_up_the_connection_there_is_where_it_is(world):
    fake, hub = world
    fake.room = OTHER_ROOM

    await hub.adopt_boot_voice_sessions(["", GUILD])

    assert hub.channel_for(GUILD) == OTHER_ROOM
    assert fake.did("join") == []


async def test_a_start_joins_no_room_nobody_asked_for(world, caplog):
    fake, hub = world

    with caplog.at_level(logging.INFO, logger="nora.infra.voice"):
        await hub.adopt_boot_voice_sessions([GUILD])

    assert (hub.session_for(GUILD), fake.asked) == (None, [])
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_start_goes_on_without_a_controller_and_says_so(world, caplog):
    _, hub = world
    hub._clients[GUILD]._base_url = "http://127.0.0.1:1"

    await hub.adopt_boot_voice_sessions([GUILD])

    assert [r for r in caplog.records if r.levelno == logging.WARNING]


async def test_events_that_were_not_heard_are_told_and_a_new_count_is_not(world, caplog):
    fake, hub = world

    for number in (1, 2, 1):  # a controller that started anew counts from one again
        hub.note_event(GUILD, number)
    assert caplog.records == []

    hub.note_event(GUILD, 4)
    assert "2 are missing" in caplog.text

    caplog.clear()
    fake.room, fake.events = ROOM, 9
    await hub.join(GUILD, ROOM)
    assert "9 were reported and 4 heard" in caplog.text
