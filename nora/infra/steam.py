"""Read Steam presence with configured credentials. Missing credentials or invalid responses
mean unavailable because neither establishes a player's state.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from itertools import batched
from typing import Any

import aiohttp

from nora.domain.activity import Activity, ActivityObservation, Availability, SourceAnswer
from nora.domain.ports import SteamPlayerState

log = logging.getLogger("nora.steam")

STEAM_SUMMARIES_URL = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"

_MAX_IDS_PER_REQUEST = 100
_STEAM_ID = re.compile(r"[0-9]{17}")
#: Steam turning Nora away: her key, or too many of her requests.
_REFUSED = frozenset({401, 403, 429})


class SteamPresenceClient:
    """Satisfies `nora.domain.ports.SteamPresenceProvider`. NEVER raises."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.steampowered.com",
        timeout_seconds: float = 8.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds

    source = "steam"

    async def observations(
        self, accounts: frozenset[str],
    ) -> AsyncIterator[ActivityObservation | SourceAnswer]:
        states: dict[int, Availability] = {
            0: "offline", 1: "online", 2: "busy", 3: "away", 4: "snooze",
            5: "looking_to_trade", 6: "looking_to_play",
        }
        askable = {account for account in accounts if _STEAM_ID.fullmatch(account)}
        for account in sorted(accounts - askable):
            # Never sent: one malformed id may cost the answer for everybody in its batch.
            yield ActivityObservation(self.source, account, datetime.now(UTC), "unavailable")
        if accounts and not askable:  # nobody to ask, so nothing it should do is failing
            yield SourceAnswer("ok")
        for batch in batched(sorted(askable), _MAX_IDS_PER_REQUEST):
            found = await self._ask(steam_ids=frozenset(batch))
            values = {} if isinstance(found, SourceAnswer) else found
            yield found if isinstance(found, SourceAnswer) else SourceAnswer("ok")
            at = datetime.now(UTC)
            for account in batch:
                player = values.get(account)
                if player is None:
                    yield ActivityObservation(self.source, account, at, "unavailable")
                elif not player.profile_public:
                    yield ActivityObservation(self.source, account, at, "private_hidden")
                else:
                    yield ActivityObservation(
                        self.source, account, at, "observed",
                        states.get(player.personastate, "unknown"),
                        (Activity("playing", player.game),) if player.game else (),
                    )

    async def summaries(
        self, *, steam_ids: frozenset[str],
    ) -> dict[str, SteamPlayerState] | None:
        """Live summaries for `steam_ids`, keyed by id. None when the read
        itself failed; an id Steam did not answer for is simply absent."""
        if not steam_ids:
            return {}
        found = await self._ask(steam_ids=steam_ids)
        return None if isinstance(found, SourceAnswer) else found

    async def _ask(
        self, *, steam_ids: frozenset[str],
    ) -> dict[str, SteamPlayerState] | SourceAnswer:
        """What Steam said of the ids, or how it failed to answer."""
        try:
            return await self._summaries(steam_ids=steam_ids)
        except Exception:  # keep transport failures out of the caller
            log.exception("steam summaries failed")
            return SourceAnswer("unavailable")

    async def _summaries(
        self, *, steam_ids: frozenset[str],
    ) -> dict[str, SteamPlayerState] | SourceAnswer:
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        params = {
            "key": self._api_key,
            # Sorted so one room asks one reproducible question (a stable
            # URL is what makes a trace re-derivable); capped at Steam's
            # documented 100 ids per request.
            "steamids": ",".join(sorted(steam_ids)[:_MAX_IDS_PER_REQUEST]),
        }
        async with aiohttp.ClientSession(timeout=timeout) as session, session.get(
            f"{self._base_url}/ISteamUser/GetPlayerSummaries/v2/",
            params=params,
        ) as response:
            if response.status != 200:
                log.warning("steam summaries answered %s", response.status)
                return SourceAnswer("refused" if response.status in _REFUSED else "unavailable")
            body: Any = await response.json(content_type=None)
        if not isinstance(body, dict):
            return SourceAnswer("unavailable")
        envelope = body.get("response")
        if not isinstance(envelope, dict):
            return SourceAnswer("unavailable")
        players = envelope.get("players")
        if not isinstance(players, list):
            return SourceAnswer("unavailable")

        out: dict[str, SteamPlayerState] = {}
        for entry in players:
            state = _parse_player(entry)
            if state is not None:
                out[state.steam_id] = state
        return out


def _parse_player(entry: Any) -> SteamPlayerState | None:
    """Skip malformed players without inventing state or discarding other entries."""
    if not isinstance(entry, dict):
        return None
    steam_id = entry.get("steamid")
    personastate = entry.get("personastate")
    if not isinstance(steam_id, str) or not steam_id:
        return None
    if not isinstance(personastate, int) or isinstance(personastate, bool):
        return None
    # A game is trusted only on a public profile: a private one is «cannot see», never «not
    # playing». personastate rides unflattened, since away and snooze are answers too.
    visibility = entry.get("communityvisibilitystate")
    game = entry.get("gameextrainfo")
    game_id = entry.get("gameid")
    return SteamPlayerState(
        steam_id=steam_id,
        personastate=personastate,
        profile_public=(visibility == 3),
        game=game if isinstance(game, str) and game else None,
        game_id=str(game_id) if isinstance(game_id, (str, int)) else None,
    )
