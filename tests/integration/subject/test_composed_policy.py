"""Subject room authority comes from the production graph and real bridge responses."""

from __future__ import annotations

import importlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiohttp import web

from nora.policy import load_policy
from nora.subject import SubjectSpec, obtain
from nora.subject.environment import IsolatedServices
from nora.subject.obtain import RoomNotInPolicyError, build_config
from tests.integration.test_the_subject_is_the_deployed_graph import (
    _bridge_app,
    _model_app,
)

GUILD = "100000000000000001"
CHANNEL = "100000000000000002"


@pytest.mark.parametrize(("available", "restored"), [(True, False), (False, False), (True, True)])
async def test_subject_uses_composed_policy_with_real_guild_directory(
    clean_pg_url, evaluation_config, tmp_path, monkeypatch, available, restored,
):
    from evals.services import obtain_replay
    from nora.agent.room import Room
    from nora.domain.ports import Roster
    from nora.infra.sql import create_sql_engine
    from nora.infra.sql.room_roster import SqlRoomRosterStore
    from nora.people.adapters.tools import _make_member_search

    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    policy = ('default = "deny"\n[[conversations]]\nplatform = "discord"\n'
              f'guild = "{GUILD}"\nlabel = "Generated guild"\npersons = "*"\n'
              'unit = "generated-unit"\n')
    spec = SubjectSpec(database_url=clean_pg_url, workdir=tmp_path,
                       room=("discord", f"{GUILD}/{CHANNEL}"), policy=policy, overrides={
                           "platforms.signal.enabled": True,
                           "platforms.signal.mode": "bridge",
                           "platforms.discord.enabled": True,
                           "platforms.discord.mode": "bridge"})
    cfg = build_config(spec)
    # A standalone policy has no observed directory and cannot authorize the room.
    assert load_policy(tmp_path / "policy.toml").conversation(*spec.room) is None
    requests, reads = [], []
    bridge = _bridge_app([])

    async def directory(request):
        body = await request.json()
        reads.append(body)
        if body == {"op": "channels", "params": {"guild_id": GUILD}}:
            return web.json_response({"available": available, "value": {
                "channels": {CHANNEL: "generated-channel"}, "threads": {}}})
        if body == {"op": "roster", "params": {"conversation_id": f"{GUILD}/{CHANNEL}"}}:
            return web.json_response({"available": True, "value": {
                "members": [["generated-user-a"], ["generated-user-b"]]}})
        if body == {"op": "roster", "params": {"conversation_id": f"{GUILD}/unknown"}}:
            return web.json_response({"available": False})
        return web.json_response({"available": False}, status=400)

    bridge.router.add_post("/v1/reads", directory)
    apps = {"platforms.discord.base_url": bridge, "platforms.signal.base_url": bridge,
            "llm.base_url": _model_app(requests)}
    apps.update({f"providers.{name}.base_url": _model_app(requests) for name in cfg.providers})
    module = importlib.import_module("nora.subject.obtain")
    compose = module.build_dependencies
    owned = []

    async def observe(*args, **kwargs):
        deps = await compose(*args, **kwargs)
        control = deps.discord_control
        session = control._session
        assert session is not None and not session.closed
        owned.append((deps, session, session.connector))
        return deps

    monkeypatch.setattr(module, "build_dependencies", observe)
    environment = IsolatedServices(database_url=clean_pg_url, applications=apps, redis=True)
    instant = datetime(2026, 1, 1, tzinfo=UTC)
    if restored:
        engine = create_sql_engine(clean_pg_url)
        try:
            await SqlRoomRosterStore(engine).record(
                platform="discord", conversation_id=spec.room[1], roster=Roster(
                    available=True, members=(frozenset({"100000000000000003"}),)),
                observed_at=instant - timedelta(seconds=1))
        finally:
            await engine.dispose()
        spec = replace(spec, now=instant, identity='[persons.ada]\nname = "Ada Example"\n'
                       '[[persons.ada.discord]]\nuser_id = "100000000000000003"\n')

    async def acquire():
        return await obtain_replay(obtain, replace(spec, environment=environment),
                                   instant if restored else None)

    async with environment:
        if available:
            subject = await acquire()
            actual = subject.deps.config_reload.policy.conversation(*spec.room)
            assert actual is not None
            assert (subject.unit, subject.culture_key) == (actual.unit, actual.primary_id)
            assert subject.unit == "generated-unit"
            assert subject.deps.config_reload.policy.rooms() == (actual,)
            from nora.platform.discord.bridge_control import BridgeDiscordRoster

            roster = BridgeDiscordRoster(control=subject.deps.discord_control)
            known = await roster.roster(conversation_id=spec.room[1])
            unknown = await roster.roster(conversation_id=f"{GUILD}/unknown")
            assert known.available and set(known.members) == {
                frozenset({"generated-user-a"}), frozenset({"generated-user-b"})}
            assert not unknown.available
            if restored:
                deps = subject.deps
                room = Room(platform="discord", conversation_id=spec.room[1], access=deps.access,
                            roster_source=deps.engagement._rosters["discord"])
                search = _make_member_search(SimpleNamespace(
                    room=room, metrics=deps.metrics, content_checks=True,
                ))
                assert (await search("Ada Example"))["status"] == "ok"
            await subject.aclose()
            assert not subject.deps.background._tasks
        else:
            with pytest.raises(RoomNotInPolicyError, match="names no conversation"):
                await acquire()
        channels = [row for row in reads if row["op"] == "channels"]
        assert channels and all(row == {"op": "channels", "params": {"guild_id": GUILD}}
                                for row in channels)
        assert [row["params"]["conversation_id"] for row in reads if row["op"] == "roster"] == (
            [spec.room[1], f"{GUILD}/unknown"] if available else [])
        assert requests == []
        assert owned and all(not deps.background._tasks for deps, _, _ in owned)
        assert all(session.closed and connector.closed for _, session, connector in owned)
        environment.check()
    assert not environment.active
