"""Return only configured IDs. A failed batch yields None, while an absent key means no reading for
that person. Record calls to verify one room-wide batch instead of per-person reads."""

from __future__ import annotations

from collections.abc import Mapping

from nora.domain.ports import DiscordPresenceState, SteamPlayerState, VoiceChannelRef


class FakeSteamPresenceProvider:

    def __init__(
        self, *, players: Mapping[str, SteamPlayerState] | None = None, fail: bool = False,
    ) -> None:
        self._players = dict(players or {})
        self.fail = fail
        self.calls: list[frozenset[str]] = []

    async def summaries(
        self, *, steam_ids: frozenset[str],
    ) -> dict[str, SteamPlayerState] | None:
        self.calls.append(steam_ids)
        if self.fail:
            return None
        if not steam_ids:
            return {}
        return {sid: self._players[sid] for sid in steam_ids if sid in self._players}


class FakeVoicePresenceSource:

    def __init__(
        self,
        *,
        channels: Mapping[str, VoiceChannelRef] | None = None,
        fail: bool = False,
    ) -> None:
        self._channels = dict(channels or {})
        self.fail = fail
        self.calls: list[frozenset[str]] = []

    async def in_voice(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, VoiceChannelRef] | None:
        self.calls.append(member_ids)
        if self.fail:
            return None
        if not member_ids:
            return {}
        return {mid: self._channels[mid] for mid in member_ids if mid in self._channels}


class FakeDiscordPresenceSource:

    def __init__(
        self,
        *,
        states: Mapping[str, DiscordPresenceState] | None = None,
        fail: bool = False,
    ) -> None:
        self._states = dict(states or {})
        self.fail = fail
        self.calls: list[frozenset[str]] = []

    async def presence(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None:
        self.calls.append(member_ids)
        if self.fail:
            return None
        if not member_ids:
            return {}
        return {mid: self._states[mid] for mid in member_ids if mid in self._states}
