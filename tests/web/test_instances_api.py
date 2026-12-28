"""`management` `instances`: the host's other agents, told to whoever looks after this one."""

import json
from types import SimpleNamespace

import pytest

from nora.app import instances_api
from nora.app.api import build_public_door, public_routes
from tests.web.test_management_reach_api import _h, _seeded

PATH = "/v1/management/instances"
OWN = "https://one.example"
TWO = {"name": "Two", "url": "https://two.example"}


@pytest.fixture
async def world(tmp_path):
    return await _seeded(tmp_path)


@pytest.fixture
def here(tmp_path, monkeypatch):
    """The file that `nora instance` keeps at the host. Without it there is no other agent."""
    monkeypatch.setattr(instances_api.instances_route, "__kwdefaults__", {
        "here": tmp_path / "agents.json"})
    return tmp_path / "agents.json"


async def _client(world, aiohttp_client):
    # This read takes nothing of the steps but the address the door was started with.
    steps = SimpleNamespace(cfg=SimpleNamespace(api=SimpleNamespace(
        public=SimpleNamespace(portal_origin=OWN))))
    return await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions,
                             topology=world.topology, authority=world.authority, steps=steps),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))


async def _told(client, person):
    answer = await (await client.get(PATH, headers=_h(person))).json()
    return answer["outcome"], (answer["payload"] or {}).get("items")


async def test_whoever_manages_is_told_each_other_agent_as_soon_as_it_is_there(
    world, aiohttp_client, here,
):
    client = await _client(world, aiohttp_client)
    assert await _told(client, "wsadmin") == ("nothing_found", None)
    here.write_text(json.dumps({"one": {"name": "One", "url": OWN}, "two": TWO}))
    assert await _told(client, "wsadmin") == ("ok", [{"id": "two", **TWO}])


@pytest.mark.parametrize("person", ["unitadmin", "roomadmin", "alice"])
async def test_nobody_else_learns_that_there_is_one(world, aiohttp_client, here, person):
    client = await _client(world, aiohttp_client)
    here.write_text(json.dumps({"two": TWO}))
    assert await _told(client, person) == ("nothing_found", None)


@pytest.mark.parametrize("words", ["{", '{"two": {"name": "Two"}}', "[]x"])
async def test_a_file_that_cannot_be_read_is_never_told_as_no_other_agent(
    world, aiohttp_client, here, words,
):
    client = await _client(world, aiohttp_client)
    here.write_text(words)
    assert await _told(client, "wsadmin") == ("unavailable", None)


async def test_who_manages_cannot_be_read_so_nothing_is_told(world, aiohttp_client, monkeypatch):
    client = await _client(world, aiohttp_client)

    async def _away(*_args, **_named):
        raise RuntimeError("away")

    monkeypatch.setattr(type(world.topology), "registry", _away)
    assert await _told(client, "wsadmin") == ("unavailable", None)
