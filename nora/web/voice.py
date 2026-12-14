"""Mount text-only voice ingress on the health app to avoid a second port. Audio stays with the wake
service. Require the bearer even on private networks and reject unset tokens because other
containers can connect. Resolve the guild's one voice-enabled room before normal Discord audit,
policy and engagement. Accept after inline ingest without awaiting downstream work."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from nora.domain.models import NormalizedMessage
from nora.infra.service_auth import service_auth_ok

log = logging.getLogger("nora.web.voice")


def register_voice(
    app: web.Application,
    *,
    ingest: Callable[[NormalizedMessage], Awaitable[None]],
    resolve_voice_room: Callable[[str], str | None],
    on_voice_event: Callable[[object], Awaitable[tuple[int, dict[str, Any]]]] | None = None,
) -> None:
    """Inject guild lookup and normal dispatch so this layer need not load policy. None refuses
    routing. Register callbacks only with a consumer, which owns validation, routing and
    response."""

    async def voice_utterance(request: web.Request) -> web.Response:
        # Checked before the body is read: an unauthenticated caller gets no
        # parse, no room resolution and no ingest.
        if not service_auth_ok(request.headers.get("Authorization")):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid body"}, status=400)
        user_id = body.get("user_id")
        text = body.get("text")
        guild_id = body.get("guild_id")
        if not (
            isinstance(user_id, str) and user_id
            and isinstance(text, str) and text.strip()
            and isinstance(guild_id, str) and guild_id
        ):
            return web.json_response(
                {"error": "user_id, text and guild_id are required"},
                status=400,
            )
        # The guild selects the room. Channel is optional provenance because only the controller
        # knows its current connection and a configured fallback could mislead traces.
        raw_channel = body.get("voice_channel_id")
        voice_channel_id = raw_channel if isinstance(raw_channel, str) and raw_channel else None
        conversation_id = resolve_voice_room(guild_id)
        if conversation_id is None:
            # Reject unmarked guilds without channel fallback to avoid recording speech in another
            # room. Count it here because scope admission never sees it.
            log.warning(
                "voice utterance from guild %s refused: no conversation in "
                "policy.toml marks voice = true for it (channel %s)",
                guild_id, voice_channel_id,
            )
            return web.json_response(
                {"error": "no voice room for this guild"}, status=400,
            )
        message = NormalizedMessage(
            platform="discord",
            conversation_id=conversation_id,
            # A voice channel is a shared room — "group", never "dm" (the
            # wake service only ever joins a guild channel).
            conversation_type="group",
            sender_id=user_id,
            # The Discord snowflake says WHO spoke (protocol-native identity); the
            # display name is Discord's to give and this path never saw it —
            # None, not a guess.
            sender_name=None,
            timestamp=int(time.time() * 1000),
            body=text,
            raw={
                "voice": True,
                "user_id": user_id,
                # PROVENANCE, never routing: `conversation_id` above is the
                # guild's text room, so these two are the only record of
                # where the sentence was actually spoken.
                "guild_id": guild_id,
                "voice_channel_id": voice_channel_id,
            },
            voice=True,
        )
        await ingest(message)
        return web.json_response({"status": "accepted"}, status=202)

    app.router.add_post("/app/v1/voice/utterance", voice_utterance)

    if on_voice_event is not None:

        async def voice_event(request: web.Request) -> web.Response:
            # Same posture as the utterance route: no bearer, no parse and no dispatch, so a
            # co-networked caller cannot detach a live guild session.
            if not service_auth_ok(request.headers.get("Authorization")):
                return web.json_response({"error": "unauthorized"}, status=401)
            try:
                body = await request.json()
            except (json.JSONDecodeError, UnicodeDecodeError):
                return web.json_response({"error": "invalid json"}, status=400)
            status, payload = await on_voice_event(body)
            return web.json_response(payload, status=status)

        app.router.add_post("/app/v1/voice/event", voice_event)
