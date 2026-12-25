"""The Signal, Telegram and Discord bridges held to the suite every server of Nora's API is held to,
each over a real Postgres and stopped in the middle of an effect."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from nora.platform.bridge.contract import (
    KIND_NAMES,
    KINDS,
    MAX_ATTACHMENTS,
    PlatformActivityQuery,
    PlatformMembersQuery,
    PlatformRoomsQuery,
)
from nora.platform.bridge.serving import RECOGNISER_ENV, services_from_env
from nora.platform.discord.bridge_app import OFFERS as DISCORD
from nora.platform.telegram.bridge import OFFERS as TELEGRAM
from scripts.api_contract import read_part
from tests import bridge_worlds
from tests.bridge_worlds import (
    FOREIGN,
    GOOD,
    NARROW,
    OTHER,
    OTHERWISE,
    ROOMS,
    VOICE_OTHERWISE,
    WORLDS,
    World,
    act,
    signal_wrapper,
    voice_act,
)
from tests.web.api_conformance import File, Narrow, Sample, Server, examine, said

pytestmark = pytest.mark.integration

#: What the suite cannot see of each bridge, so a new gap is not taken for one of these.
UNCHECKED: dict[str, set[str]] = {"discord": {
    f"POST /v1/voice/operations {kind}: no sample of the operation"
    for kind in ("clear", "pause", "resume")}}


def _sample(world: World, kind: str) -> Sample:
    return Sample(lambda: act(kind, world.platform, world.line),
                  lambda body: {**body, **OTHERWISE[kind]})


def _voice_sample(kind: str) -> Sample:
    return Sample(lambda: voice_act(kind), lambda body: {**body, **VOICE_OTHERWISE[kind]})


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_bridge_keeps_every_rule_of_the_one_api(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        address, room = await world.start(), ROOMS[platform]

        async def _effects() -> int:
            return world.outside.effects

        async def _lose() -> None:
            world.outside.loses_next = True

        async def _break() -> None:
            world.outside.breaks_next = True

        (tmp_path / "attachments").mkdir(exist_ok=True)
        (tmp_path / "attachments" / "a1b2").write_bytes(b"the bytes of a picture")
        report = await examine(Server(
            address=address, document=read_part(f"{platform}-bridge"),
            credentials={"service": GOOD}, other=OTHER, foreign=FOREIGN,
            operations={f"platform.{kind}": _sample(world, kind) for kind in KIND_NAMES} | (
                {} if platform != "discord" else {
                    f"voice.{kind}": _voice_sample(kind) for kind in VOICE_OTHERWISE}),
            queries={"platform.rooms": {"room": room}, "platform.members": {"room": room},
                     "platform.activity": {"kind": "online", "people": ["100000000000000004"]}},
            narrow=Narrow(NARROW, frozenset({"platform.own-accounts", "platform.rooms"})),
            files={} if platform == "telegram" else {
                "platform": File("a1b2", b"the bytes of a picture")},
            effects=_effects, restart=world.start, lose_the_next_answer=_lose,
            break_the_next_answer=_break))

    for line in (*report.unchecked, *said(report)):
        print("told:", line)
    assert said(report) == []
    assert {line for line in report.unchecked if "/v1/voice/" in line} == UNCHECKED.get(
        platform, set())


async def _document(address: str) -> dict[str, Any]:
    async with aiohttp.ClientSession() as session, session.get(
            f"{address}/v1/contract", headers={"Authorization": f"Bearer {GOOD}"}) as answer:
        told: dict[str, Any] = await answer.json()
        return told


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_bridge_serves_the_document_that_is_committed_for_it(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        served = await _document(await world.start())

    assert json.loads(json.dumps(served)) == read_part(f"{platform}-bridge")


def test_every_list_a_caller_sends_has_a_most() -> None:
    """One small request could else name the same large file over and over."""
    def unbounded(at: Any, path: str) -> list[str]:
        if isinstance(at, list):
            return [found for item in at for found in unbounded(item, path)]
        if not isinstance(at, dict):
            return []
        here = [path] if at.get("type") == "array" and "maxItems" not in at else []
        return here + [found for key, item in at.items()
                       for found in unbounded(item, f"{path}/{key}")]

    asked = {kind.__name__: kind.model_json_schema() for kind in (
        *KINDS, PlatformRoomsQuery, PlatformMembersQuery, PlatformActivityQuery)}
    assert unbounded(asked, "") == []
    assert asked["Send"]["properties"]["attachments"]["maxItems"] == MAX_ATTACHMENTS == 10


def test_every_bridge_offers_what_its_document_says() -> None:
    for platform, offers in (("signal", signal_wrapper().OFFERS), ("discord", DISCORD),
                             ("telegram", TELEGRAM)):
        entry = read_part(f"{platform}-bridge")["paths"]["/v1/platform/operations"]["post"]
        assert set(entry["x-nora-unsupported"]) == KIND_NAMES - offers, platform


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_bridge_that_knows_no_caller_is_live_not_ready_and_answers_nobody(
    platform: str, clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The container is unhealthy and says which setting is missing; nothing is open meanwhile."""
    monkeypatch.setattr(
        bridge_worlds, "SERVICES", dict.fromkeys(WORLDS, services_from_env({})))
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        address = await world.start()
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {GOOD}"}) as nora:
            async with nora.get(f"{address}/live") as live, nora.get(f"{address}/ready") as ready:
                assert (live.status, ready.status) == (200, 503)
                assert RECOGNISER_ENV in (await ready.json())["reason"]
            async with nora.get(f"{address}/v1/platform/own-accounts") as told, nora.post(
                    f"{address}/v1/platform/operations",
                    json=act("send", platform, world.line)) as done:
                assert (told.status, done.status) == (401, 401)
        assert world.outside.effects == 0
