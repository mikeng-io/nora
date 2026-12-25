"""The Signal, Telegram and Discord bridges held to the suite every server of Nora's API is held to,
each over a real Postgres and stopped in the middle of an effect."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from nora.platform.bridge.contract import KIND_NAMES
from nora.platform.discord.bridge_app import OFFERS as DISCORD
from nora.platform.telegram.bridge import OFFERS as TELEGRAM
from scripts.api_contract import read_part
from tests.bridge_worlds import (
    FOREIGN,
    GOOD,
    NARROW,
    OTHER,
    OTHERWISE,
    ROOMS,
    WORLDS,
    World,
    act,
    signal_wrapper,
)
from tests.web.api_conformance import File, Narrow, Sample, Server, examine, said

pytestmark = pytest.mark.integration

#: What the suite cannot see of each bridge, so a new gap is not taken for one of these.
UNCHECKED: dict[str, set[str]] = {}


def _sample(world: World, kind: str) -> Sample:
    return Sample(lambda: act(kind, world.platform, world.line),
                  lambda body: {**body, **OTHERWISE[kind]})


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
            operations={f"platform.{kind}": _sample(world, kind) for kind in KIND_NAMES},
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


def test_every_bridge_offers_what_its_document_says() -> None:
    for platform, offers in (("signal", signal_wrapper().OFFERS), ("discord", DISCORD),
                             ("telegram", TELEGRAM)):
        entry = read_part(f"{platform}-bridge")["paths"]["/v1/platform/operations"]["post"]
        assert set(entry["x-nora-unsupported"]) == KIND_NAMES - offers, platform
