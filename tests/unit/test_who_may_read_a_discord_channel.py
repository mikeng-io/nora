"""Who may read a channel, told by discord.py's own rule over its own objects: the whole answer or
none. A role the client does not hold makes the library say that somebody may not read."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import discord
import pytest

from nora.platform.discord.roster import channel_readers

GUILD, CHANNEL, THREAD = 100, 200, 300
OWNER, ADMIN, GUEST, PLAIN, SILENCED = 1, 2, 3, 4, 5
EVERYONE, ADMINS, GUESTS = GUILD, 11, 12
VIEW = discord.Permissions(view_channel=True).value
ROOM = f"{GUILD}/{CHANNEL}"
WHO_MAY = {str(OWNER), str(ADMIN), str(GUEST)}
LATER = "2999-01-01T00:00:00+00:00"


def _role(key: int, permissions: int = 0) -> dict[str, Any]:
    return {"id": str(key), "name": f"role {key}", "permissions": str(permissions),
            "position": 1, "color": 0, "colors": {"primary_color": 0}, "hoist": False,
            "managed": False, "mentionable": False, "flags": 0}


def _member(key: int, *roles: int, silenced: bool = False) -> dict[str, Any]:
    return {"user": {"id": str(key), "username": f"m{key}", "discriminator": "0", "avatar": None},
            "roles": [str(role) for role in roles], "joined_at": None, "flags": 0,
            "communication_disabled_until": LATER if silenced else None}


def _server(*, kind: int = 0, thread: int | None = None) -> SimpleNamespace:
    """A server whose channel is closed to everyone and open to guests, held by a client."""
    state: Any = SimpleNamespace(
        self_id=999, shard_count=1, cache_guild_expressions=False, http=None,
        member_cache_flags=discord.MemberCacheFlags.all(), store_user=lambda data, cache=True: (
            discord.User(state=state, data=data)))
    state.user = SimpleNamespace(id=999)
    closed = [{"id": str(EVERYONE), "type": 0, "allow": "0", "deny": str(VIEW)},
              {"id": str(GUESTS), "type": 0, "allow": str(VIEW), "deny": "0"}]
    channel = {"id": str(CHANNEL), "type": kind, "name": "guests", "position": 1,
               "permission_overwrites": closed, "bitrate": 64000, "user_limit": 0}
    guild = discord.Guild(state=state, data={  # type: ignore[typeddict-item]
        "id": str(GUILD), "name": "a server", "owner_id": str(OWNER), "member_count": 5,
        "roles": [_role(EVERYONE, VIEW), _role(ADMINS, discord.Permissions(
            administrator=True).value), _role(GUESTS)],
        "channels": [channel], "members": [
            _member(OWNER), _member(ADMIN, ADMINS), _member(GUEST, GUESTS, silenced=True),
            _member(PLAIN), _member(SILENCED, silenced=True)]})
    held: dict[int, Any] = {CHANNEL: guild.get_channel(CHANNEL)}
    if thread is not None:
        held[THREAD] = discord.Thread(guild=guild, state=state, data={  # type: ignore[typeddict-item]
            "id": str(THREAD), "parent_id": str(CHANNEL), "owner_id": str(GUEST), "type": thread,
            "name": "aside", "message_count": 0, "member_count": 1, "thread_metadata": {
                "archived": False, "auto_archive_duration": 60, "archive_timestamp": LATER}})
    return SimpleNamespace(guild=guild, held=held, get_channel=held.get)


def _readers(server: Any, room: str = ROOM, *, gone: tuple[int, ...] = ()) -> Any:
    return channel_readers(server, SimpleNamespace(gone_roles=set(gone)), room)


@pytest.mark.parametrize("kind", [0, 2], ids=["text", "voice"])
def test_the_owner_an_administrator_and_whom_a_role_lets_in_may_read_and_no_other(kind) -> None:
    assert _readers(_server(kind=kind)) == WHO_MAY


def test_an_open_thread_has_its_channels_readers_and_a_private_one_none_that_can_be_told() -> None:
    assert _readers(_server(thread=11), f"{GUILD}/{THREAD}") == WHO_MAY
    assert _readers(_server(thread=12), f"{GUILD}/{THREAD}") is None


def test_a_role_not_held_yet_leaves_who_may_read_unknown_and_a_deleted_one_does_not() -> None:
    server = _server()
    server.guild._add_member(discord.Member(
        guild=server.guild, state=server.guild._state, data=_member(6, 13)))
    assert _readers(server) is None
    assert _readers(server, gone=(13,)) == WHO_MAY
    # Whoever may read already needs no other role to.
    server.guild._remove_role(ADMINS)
    assert _readers(server, gone=(13,)) is None
    server.guild._add_member(discord.Member(
        guild=server.guild, state=server.guild._state, data=_member(ADMIN, GUESTS, ADMINS)))
    assert _readers(server, gone=(13,)) == WHO_MAY


def test_without_the_role_everyone_has_nobody_can_be_told() -> None:
    server = _server()
    server.guild._remove_role(EVERYONE)
    assert _readers(server) is None


def test_a_private_message_or_another_servers_channel_is_no_channel_of_the_server() -> None:
    server = _server()
    assert _readers(server, f"{GUILD + 1}/{CHANNEL}") is None
    server.held[CHANNEL] = discord.DMChannel(
        me=server.guild._state.user, state=server.guild._state,
        data={"id": str(CHANNEL), "type": 1, "recipients": []})  # type: ignore[typeddict-item]
    assert _readers(server) is None
    assert channel_readers(_server(), None, ROOM) is None
