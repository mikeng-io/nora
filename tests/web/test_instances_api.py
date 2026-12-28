"""`management` `instances`: the installation's other agents, told to whoever looks after this one."""

from types import SimpleNamespace

import pytest

from nora.app.api import build_public_door, public_routes
from nora.config_api import OtherAgentConfig
from tests.web.test_management_reach_api import _h, _seeded

PATH = "/v1/management/instances"
TWO = OtherAgentConfig(name="Two", url="https://two.example")


@pytest.fixture
async def world(tmp_path):
    return await _seeded(tmp_path)


async def _client(world, aiohttp_client, **others):
    # This read takes nothing of the steps but the settings the door started with.
    steps = SimpleNamespace(cfg=SimpleNamespace(api=SimpleNamespace(instances=others)))
    return await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions,
                             topology=world.topology, authority=world.authority, steps=steps),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))


async def _told(client, person):
    answer = await (await client.get(PATH, headers=_h(person))).json()
    return answer["outcome"], (answer["payload"] or {}).get("items")


async def test_whoever_manages_the_instance_is_told_each_other_agent_and_its_address(
    world, aiohttp_client,
):
    client = await _client(world, aiohttp_client, two=TWO)
    assert await _told(client, "wsadmin") == (
        "ok", [{"id": "two", "name": "Two", "url": "https://two.example"}])


@pytest.mark.parametrize("person", ["unitadmin", "roomadmin", "alice"])
async def test_nobody_else_learns_that_there_is_one(world, aiohttp_client, person):
    alone = await _client(world, aiohttp_client)
    beside = await _client(world, aiohttp_client, two=TWO)
    assert await _told(alone, person) == await _told(beside, person) == ("nothing_found", None)


async def test_who_manages_cannot_be_read_so_nothing_is_told(world, aiohttp_client, monkeypatch):
    client = await _client(world, aiohttp_client, two=TWO)

    async def _away(*_args, **_named):
        raise RuntimeError("away")

    monkeypatch.setattr(type(world.topology), "registry", _away)
    assert await _told(client, "wsadmin") == ("unavailable", None)
