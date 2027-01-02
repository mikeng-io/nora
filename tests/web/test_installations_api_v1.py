"""`GET /v1/system/installations` through the real public door: what this installation offers, the
same for everyone signed in, and nothing of how it is set up. Generated placeholders."""

from __future__ import annotations

import json
from typing import Any

import pytest

from nora.app.api import build_public_door, public_routes
from nora.app.installation_api import installation_item, installations_route
from nora.config import CognitionConfig, PresenceConfig
from nora.config.api import ApiConfig
from nora.infra.push_keys import new_key_pair
from tests.builders import override_config
from tests.web.outside_door import outside
from tests.web.test_management_reach_api import _h, _seeded

PATH = "/v1/system/installations"


@pytest.fixture
async def door(tmp_path: Any, aiohttp_client: Any, example_config: Any) -> Any:
    world = await _seeded(tmp_path)
    cfg = override_config(example_config, {
        "presence": PresenceConfig(enabled=True, retention_days=30),
        "cognition": CognitionConfig(timezone="Europe/Lisbon")})
    return await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions,
                             installation=installation_item(cfg)),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))


async def test_everyone_signed_in_reads_the_same_one_item_and_nobody_else_does(door: Any) -> None:
    told = {}
    for person in ("spaceadmin", "carol"):  # one manages; the other is denied and manages nothing
        response = await door.get(PATH, headers=_h(person))
        assert response.status == 200
        told[person] = (await response.json())["payload"]
    assert told["spaceadmin"] == told["carol"]
    assert told["carol"]["items"] == [
        {"id": "installation", "timezone": "Europe/Lisbon", "map_seconds": 30 * 86_400,
         "notification_key": None, "uploads": None, "apps": [], "features": []}]
    assert told["carol"]["complete"] is True and told["carol"]["next_cursor"] is None

    refused = await door.get(PATH)
    assert refused.status == 401 and "Asia" not in json.dumps(await refused.json())


def test_it_says_what_the_settings_allow_and_null_for_what_is_off(example_config: Any) -> None:
    said = installation_item(override_config(example_config, {
        "presence": PresenceConfig(enabled=False, retention_days=30),
        "cognition": CognitionConfig(timezone="Europe/Lisbon")}))

    assert (said.timezone, said.map_seconds) == ("Europe/Lisbon", None)


def test_it_gives_the_key_devices_register_for_only_while_they_are_told(
    example_config: Any,
) -> None:
    public, _ = new_key_pair()
    settings = {"public_key": public, "private_key_env": "FIXTURE_NAME"}
    for on in (True, False):
        said = installation_item(override_config(example_config, {"api": ApiConfig.model_validate({
            "public": {"portal_origin": "https://portal.example"},
            "notifications": {**settings, "enabled": on}})}))
        assert said.notification_key == (public if on else None)
        assert "FIXTURE_NAME" not in said.model_dump_json()


def test_it_says_what_may_be_sent_in_only_where_files_are_kept(example_config: Any) -> None:
    kept = example_config.media.model_copy(update={
        "enabled": True, "max_bytes": 4096,
        "rustfs": example_config.media.rustfs.model_copy(update={"enabled": True})})
    off = kept.model_copy(update={"enabled": False})

    said = installation_item(override_config(example_config, {"media": kept})).uploads
    assert said is not None and said.model_dump() == {
        "size": 4096, "count": 10, "media_types": None, "voice_seconds": None}
    assert installation_item(override_config(example_config, {"media": off})).uploads is None


def test_it_names_each_app_with_its_page_and_not_how_it_is_registered(example_config: Any) -> None:
    said = installation_item(override_config(example_config, {"api": ApiConfig.model_validate({
        "public": {"portal_origin": "https://portal.example", "url": "https://portal.example"},
        "apps": {"example-game": {"name": "Example Game", "url": "https://game.example/enter",
                                  "redirect_url": "https://game.example/enter/back"}}})}))
    assert [app.model_dump() for app in said.apps] == [
        {"name": "Example Game", "url": "https://game.example/enter"}]
    assert "/back" not in said.model_dump_json() and "example-game" not in said.model_dump_json()


async def test_an_mcp_client_is_told_no_key_and_nothing_of_the_map(
    aiohttp_client: Any, example_config: Any,
) -> None:
    item = installation_item(override_config(example_config, {
        "presence": PresenceConfig(enabled=True, retention_days=30)})).model_copy(
            update={"notification_key": "generated-key"})
    client = await outside(aiohttp_client, "carol", routes=(installations_route(item),))
    [told] = await client.items(PATH)
    assert set(told) == {"id", "timezone", "uploads", "apps", "features"}
