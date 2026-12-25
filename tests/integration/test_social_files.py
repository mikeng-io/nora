"""The files of the recorded Instagram stream: fetched from their public addresses whatever way
direct messages arrive, and fetched once more for an item recorded without any."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.app.composition import build_dependencies
from nora.domain.media import MediaRef
from nora.domain.social_stream import Page
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import ROW_HISTORY, SOCIAL_ITEM
from nora.infra.sql.social_choice_store import SqlSocialChoiceStore
from tests.builders import override_config
from tests.infra.recognition_world import FAMILY, FRIENDS
from tests.infra.recognition_world import World as Stores
from tests.integration.test_social_poller import (
    ADA,
    BEA,
    World,
    frame,
    held,
    post,
    probe,
    quiet,
    story,
)
from tests.test_composition import cfg, owned_dependencies  # noqa: F401

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "instagram_bridge"
_CUSTODY_KEY = "generated-direct-message-key"


@pytest.fixture
async def instagram_bridge(aiohttp_server: Any) -> str:
    """The bridge as it answers: feeds with public addresses, and custody for direct messages
    alone."""
    def answer(name: str) -> Any:
        body = json.loads((_FIXTURES / name).read_text())["body"]

        async def handler(_: web.Request) -> web.Response:
            return web.json_response(body)

        return handler

    async def attachment(request: web.Request) -> web.Response:
        if request.match_info["key"] != _CUSTODY_KEY:
            return web.json_response({"error": "not_found"}, status=404)
        return web.Response(body=b"a direct message's picture")

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"session": "authenticated"})

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/accounts/{igid}", answer("account_ok.json"))
    app.router.add_get("/accounts/{igid}/story", answer("story_found.json"))
    app.router.add_get("/accounts/{igid}/items", answer("items_last_page.json"))
    app.router.add_get("/v1/platform/blobs/{key}", attachment)
    return str((await aiohttp_server(app)).make_url("")).rstrip("/")


@pytest.mark.parametrize("mode", ["bridge", "direct"])
async def test_the_stream_keeps_its_files_whatever_way_direct_messages_arrive(
    mode, cfg, instagram_bridge, tmp_path, monkeypatch,
) -> None:
    async def cdn(url: str, **_: Any) -> tuple[int, int, bytes]:
        data = f"bytes at {url}".encode()
        return 200, len(data), data

    # The process boundary: the source fetches HTTPS addresses on Instagram's own hosts only.
    monkeypatch.setattr("nora.platform.instagram.media.get_bounded", cdn)
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    (tmp_path / "identity.toml").write_text(
        f'[persons.ada]\nname = "Ada"\n[[persons.ada.instagram]]\nigid = "{ADA}"\n')
    (tmp_path / "policy.toml").write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\nid = "g1"\nlabel = "g1"\n'
        'unit = "friends"\npersons = ["ada"]\n')
    deps = await build_dependencies(override_config(cfg, {
        "platforms.instagram.mode": mode, "platforms.instagram.base_url": instagram_bridge,
        "social.instagram.enabled": True, "social.instagram.base_url": instagram_bridge,
        "social.poll.enabled": True, "social.poll.jitter_seconds": 0,
    }))

    await deps.social_poller.tick()

    async with deps.social_poller._store._engine.connect() as conn:
        kept = dict((await conn.execute(
            sa.select(SOCIAL_ITEM.c.item_id, SOCIAL_ITEM.c.media_ref))).tuples().all())
    assert set(kept) == {
        "900000000000000001", "900000000000000002", "900000000000000003_10000001", "2001", "2002",
    }
    assert all(kept.values()), f"recorded without a file: {kept}"
    assert (await deps.blobs.get(key=kept["2001"])).startswith(b"bytes at https://")
    if mode == "bridge":
        got = await deps.ingest._media_sources.for_platform("instagram").fetch(
            ref=MediaRef(platform_id=_CUSTODY_KEY, media_type="image/*"))
        assert got.data == b"a direct message's picture"


# ---- an item recorded without a file ----------------------------------------


@pytest.fixture
async def stores(clean_pg_url: str) -> Stores:
    return Stores(create_sql_engine(clean_pg_url))


@pytest.fixture
def world(stores: Stores) -> World:
    """Ada is in two units and Bea in one, and every item is registered in the units it is seen
    in."""
    found = World(store=stores.store, engine=stores.engine)
    quiet(found, ADA, BEA)
    return found


async def _files(world: World, item_id: str) -> dict[str, str | None]:
    async with world.engine.connect() as conn:
        return dict((await conn.execute(sa.select(
            SOCIAL_ITEM.c.unit, SOCIAL_ITEM.c.media_ref,
        ).where(SOCIAL_ITEM.c.item_id == item_id))).tuples().all())


def _sha(item_id: str) -> str:
    return hashlib.sha256(f"bytes of {item_id}".encode()).hexdigest()


async def _posted_without_its_file(world: World, item_id: str) -> Any:
    """A poller that has just recorded Ada's post while the CDN held nothing."""
    world.source.probes[ADA] = probe(posts=1)
    world.source.pages[ADA] = Page(items=(post(world, item_id),), next_cursor=None)
    world.media.blobs.clear()
    poller = world.poller(recount_interval_hours=24)
    await poller.tick()
    assert await _files(world, item_id) == {FRIENDS: None, FAMILY: None}
    return poller


async def test_a_post_recorded_without_its_file_gets_it_at_the_next_list_read(world) -> None:
    poller = await _posted_without_its_file(world, "p1")
    held(world, "p1")

    world.clock.at(hours=25)
    await poller.tick()

    assert await _files(world, "p1") == {FRIENDS: _sha("p1"), FAMILY: _sha("p1")}
    [waiting] = await world.store.unperceived(since=world.clock.now, limit=10)
    assert waiting.media == (_sha("p1"),), "the file is read for its content like any other"
    h = ROW_HISTORY.c
    async with world.engine.connect() as conn:
        versions = (await conn.scalars(sa.select(h.image["media_ref"].astext).where(
            h.table_name == "social_item", h.image["unit"].astext == FRIENDS,
        ).order_by(h.id))).all()
    assert versions == [None, _sha("p1")], "what was held before the file came stays on record"

    fetched = list(world.media.fetched)
    world.clock.at(hours=50)
    await poller.tick()
    assert world.media.fetched == fetched, "a kept file is never fetched again"


async def test_a_story_still_up_is_read_again_for_a_frame_without_its_file(world) -> None:
    world.source.probes[ADA] = probe(marker=100, posts=0)
    world.source.stories[ADA] = story(frame("f1", world.clock))
    await world.poller().tick()
    assert await _files(world, "f1") == {FRIENDS: None, FAMILY: None}
    held(world, "f1")

    restarted = world.poller()
    world.clock.at(hours=7)
    await restarted.tick()
    assert await _files(world, "f1") == {FRIENDS: _sha("f1"), FAMILY: _sha("f1")}
    assert world.source.reads("story") == [ADA, ADA], "the marker had not moved"

    world.clock.at(hours=14)
    await restarted.tick()
    assert world.source.reads("story") == [ADA, ADA], "nothing is owed any more"


async def test_a_file_that_never_comes_is_tried_once_more_and_not_again(world) -> None:
    world.source.probes[ADA] = probe(marker=100, posts=0)
    world.source.stories[ADA] = story(frame("f1", world.clock, expires_in=48))
    poller = world.poller()
    for hours in (0, 6, 12, 18):
        world.clock.at(hours=hours)
        await poller.tick()
    assert len(world.media.fetched) == 2
    assert world.source.reads("story") == [ADA, ADA]
    assert len(world.source.reads("probe")) > 4, "the probes went on"


async def test_a_copy_that_was_forgotten_stays_without_its_file(world, stores) -> None:
    poller = await _posted_without_its_file(world, "p1")
    await SqlCognitiveGraph(stores.engine).tombstone(
        SOCIAL_ITEM, row_id=await stores.graph_id("p1", FAMILY), unit=FAMILY, content_hash="0")
    held(world, "p1")

    world.clock.at(hours=25)
    await poller.tick()

    assert await _files(world, "p1") == {FRIENDS: _sha("p1"), FAMILY: None}


async def test_a_file_is_owed_only_for_posters_known_to_allow_it(world) -> None:
    world.source.probes |= {ADA: probe(posts=1), BEA: probe(posts=1)}
    world.source.pages |= {
        ADA: Page(items=(post(world, "p1"),), next_cursor=None),
        BEA: Page(items=(post(world, "p2", BEA),), next_cursor=None),
    }
    world.media.blobs.clear()
    await world.poller().tick()
    both = ("p1", "p2")
    assert await world.store.without_file(network="instagram", item_ids=both) == set(both)

    async def social_off(posters: Any) -> set[str]:
        return {"bea"} & set(posters)

    managed = SqlSocialChoiceStore(world.engine, social_off=social_off)
    assert await managed.without_file(network="instagram", item_ids=both) == {"p1"}
