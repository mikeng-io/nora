"""A GIF reaches each platform in the form it plays there, whichever tool sent it, or not at all."""

from __future__ import annotations

import shutil
import tempfile
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestServer

from nora.domain.models import ConversationTarget
from nora.domain.ports import OutboundAttachment, SendResult
from nora.infra import animation
from nora.infra.animation import GifLimits
from nora.platform.bridge.animation import ANIMATIONS, as_played
from nora.platform.bridge.calls import BridgeCalls
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.contract import MAX_FILE_BYTES
from nora.platform.registry import PLATFORM_NAMES
from nora.subject.platform_bridge import StandInBridge
from tests.builders import gif_bytes, gif_that_stands_still

GIF = gif_bytes("red", "blue", "green")


def _file(content: bytes, media_type: str = "image/gif", name: str = "a.gif") -> OutboundAttachment:
    return OutboundAttachment(content=content, media_type=media_type, filename=name)


async def _send(
    platform: str, *files: OutboundAttachment,
) -> tuple[SendResult, list[tuple[dict, bytes | None]]]:
    """What became of the send, and each file as the platform's bridge was asked to send it."""
    bridge = StandInBridge(platform)
    async with TestServer(bridge.app()) as server:
        endpoint = BridgeEndpoint(str(server.make_url("")).rstrip("/"), "synthetic")
        nora = BridgeAdapter(platform, endpoint)
        try:
            sent = await nora.send(target=ConversationTarget(platform, "room", "group"),
                                   text="look", attachments=files)
        finally:
            await nora.close()
        async with BridgeCalls(endpoint) as calls:
            asked = [(dict(one), await calls.get_file(one["key"])) for act in bridge.actions
                     for one in act["request"]["attachments"]]
    return sent, asked


def test_every_platform_says_how_it_plays_an_animation():
    assert set(ANIMATIONS) == set(PLATFORM_NAMES)


@pytest.mark.parametrize("platform", ["signal", "discord", "instagram"])
async def test_a_platform_that_plays_a_gif_gets_the_very_bytes_and_no_new_word(platform):
    sent, asked = await _send(platform, _file(GIF))
    assert sent.ok
    [(said, held)] = asked
    assert held == GIF
    # A bridge of the release before knows no other word, and refuses a message that has one.
    assert {word: said[word] for word in said if word != "key"} == {
        "file_name": "a.gif", "media_type": "image/gif"}


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="real ffmpeg not installed here")
@pytest.mark.parametrize("declared", ["image/gif", "image/*"])
async def test_whatsapp_gets_the_animation_as_a_video_that_is_marked_as_one(declared):
    sent, asked = await _send(
        "whatsapp", _file(GIF, declared), _file(b"a clip", "video/mp4", "clip.mp4"))
    assert sent.ok
    [(loop, video), (clip, untouched)] = asked
    assert (loop["media_type"], loop["file_name"], loop.get("animated")) == (
        "video/mp4", "a.mp4", True)
    assert video is not None and video[4:8] == b"ftyp"
    assert "animated" not in clip and untouched == b"a clip"  # somebody's video stays a video


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="real ffmpeg not installed here")
@pytest.mark.parametrize(("name", "told"), [
    ("", "animation.mp4"), (".", "animation.mp4"), ("..", "animation.mp4"), ("a", "a.mp4"),
    ("a/b.gif", "b.mp4"), (".gif", "gif.mp4")])
async def test_a_name_that_names_no_file_does_not_stop_the_animation(name, told):
    ready = await as_played("whatsapp", [_file(GIF, name=name)])
    assert ready is not None and [file.filename for file in ready] == [told]


def test_the_video_is_never_larger_than_a_bridge_takes():
    assert GifLimits().video_bytes <= MAX_FILE_BYTES


async def test_a_gif_of_one_picture_goes_to_whatsapp_as_the_picture_it_is():
    still = gif_that_stands_still()
    sent, asked = await _send("whatsapp", _file(still))
    assert sent.ok
    [(said, held)] = asked
    assert (said["media_type"], held, "animated" in said) == ("image/gif", still, False)


async def test_a_broken_gif_sends_nothing_to_whatsapp(caplog):
    sent, asked = await _send("whatsapp", _file(GIF[:-20]))
    assert (sent.ok, sent.uncertain, asked) == (False, False, [])
    assert "platform=whatsapp, reason=gif_broken" in caplog.text


async def test_a_disk_that_takes_no_file_leaves_no_doubt_about_the_send(monkeypatch, tmp_path):
    # Only the conversion's: the bridge of this test keeps files of its own.
    monkeypatch.setattr(animation, "tempfile", SimpleNamespace(
        TemporaryDirectory=lambda **how: tempfile.TemporaryDirectory(
            dir=tmp_path / "gone", **how)))
    sent, asked = await _send("whatsapp", _file(GIF))
    assert (sent.ok, sent.uncertain, asked) == (False, False, [])


async def test_without_ffmpeg_nothing_is_sent_to_whatsapp(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("PATH", str(tmp_path))
    sent, asked = await _send("whatsapp", _file(GIF))
    assert (sent.ok, sent.uncertain, asked) == (False, False, [])
    assert "platform=whatsapp, reason=not_made" in caplog.text


async def test_telegram_is_asked_for_nothing_with_an_animation(caplog):
    sent, asked = await _send("telegram", _file(GIF))
    assert (sent.ok, sent.uncertain, asked) == (False, False, [])
    assert "platform=telegram, reason=unsupported" in caplog.text
