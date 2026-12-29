"""What is checked of a send before anything is asked of the platform, and of a bridge's callers
before it starts."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestServer
from pydantic import ValidationError

from nora.app.bridge_endpoints import shared_by_bridges
from nora.domain.models import ConversationTarget
from nora.domain.ports import Mention
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.contract import Send
from nora.platform.bridge.custody import Custody
from nora.platform.bridge.serving import RECOGNISER_ENV, services_from_env
from nora.subject.platform_bridge import StandInBridge
from nora.web.v1.services import issue_service_credential


def _send(text: str, *spans: tuple[int, int]) -> Send:
    return Send.model_validate({
        "id": "1", "kind": "send", "authority": {"kind": "work", "id": "1"}, "direct": False,
        "subject": "room", "text": text,
        "mentions": [{"start": s, "length": n, "account": "7"} for s, n in spans]})


@pytest.mark.parametrize(("text", "spans"), [
    ("@ada hello", [(0, 11)]),  # past the end
    ("@ada hello", [(10, 1)]),
    ("@ada @bo", [(0, 5), (4, 3)]),  # over one another, in either order
    ("@ada @bo", [(5, 3), (0, 6)]),
    ("@ada", [(0, 4), (0, 4)]),
    ("@ada", [(-1, 2)]),
    ("@ada", [(0, 0)]),
])
def test_a_mention_outside_the_text_or_over_another_is_no_send(
    text: str, spans: list[tuple[int, int]],
) -> None:
    with pytest.raises(ValidationError):
        _send(text, *spans)


def test_mentions_that_touch_and_end_the_text_are_counted_in_its_units() -> None:
    # The emoji is one character and two units.
    assert len(_send("🙂@ada@bo", (6, 3), (2, 4)).mentions) == 2


async def test_a_mention_that_does_not_fit_costs_the_name_and_never_the_message() -> None:
    bridge = StandInBridge("telegram")
    async with TestServer(bridge.app()) as server:
        nora = BridgeAdapter("telegram", BridgeEndpoint(
            str(server.make_url("")).rstrip("/"), "synthetic"))
        try:
            sent = await nora.send(
                target=ConversationTarget("telegram", "room", "group"), text="🙂@ada@bo",
                mentions=tuple(Mention(start=start, length=length, recipient="7") for
                               start, length in ((6, 3), (2, 4), (3, 2), (-1, 2), (0, 0), (8, 2))))
        finally:
            await nora.close()
    assert sent.ok
    [act] = bridge.actions
    assert [(m["start"], m["length"]) for m in act["request"]["mentions"]] == [(2, 4), (6, 3)]


def test_the_files_of_a_send_are_looked_at_before_one_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "a").write_bytes(b"123")
    (tmp_path / "b").write_bytes(b"456")
    held = Custody(tmp_path, source="a-bridge", max_bytes=6)
    monkeypatch.setattr(Path, "read_bytes", lambda _path: pytest.fail("a file was read"))
    assert held.files_of([{"key": "a"}, {"key": "b"}]) == [
        path.resolve() for path in (tmp_path / "a", tmp_path / "b")]
    assert held.files_of([{"key": "a"}, {"key": "gone"}]) == "attachment_missing"
    assert held.files_of([{"key": "a"}, {"key": "b"}, {"key": "a"}]) == "files_too_large"
    assert Custody(None, source="a-bridge").files_of([{"key": "a"}]) == "attachment_missing"
    # Neither Signal nor Discord can be told that a video is an animation: it is no plain video.
    assert held.files_of([{"key": "a", "animated": True}]) == "unsupported"


@pytest.mark.parametrize("name", ["NORA_BRIDGE_TOKEN", "NORA_BRIDGE_API_TOKEN"])
def test_the_shared_bearer_is_nobodys_credential(name: str) -> None:
    credential, recogniser = issue_service_credential()
    with pytest.raises(SystemExit, match=name):
        services_from_env({RECOGNISER_ENV: recogniser, name: credential})
    assert services_from_env({RECOGNISER_ENV: recogniser, name: "another"}).names == ("nora",)


def test_nora_does_not_start_with_a_bridges_credential_as_the_audio_controllers() -> None:
    cfg = SimpleNamespace(
        platforms=[("signal", SimpleNamespace(credential_env="S")),
                   ("discord", SimpleNamespace(credential_env="D"))],
        speech=SimpleNamespace(tts=SimpleNamespace(controller_credential_env="SHARED")),
        credentials={"S": "one", "D": "two", "SHARED": "two"})
    assert shared_by_bridges(cfg) == ["D", "SHARED"]
    cfg.credentials["SHARED"] = "three"
    assert shared_by_bridges(cfg) == []
    cfg.platforms[0][1].credential_env = "D"  # one name for two bridges is one credential
    assert shared_by_bridges(cfg) == ["D"]
