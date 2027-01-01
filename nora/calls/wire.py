"""Builds each side of a live call: the public door's part, the main process's and the call host's
(docs/design/voice/live-call.md)."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from nora.calls.adapters.door import DoorCalls
from nora.calls.adapters.gemini import GeminiLive
from nora.calls.adapters.host import CallHost
from nora.calls.adapters.offers import CallOfferItem
from nora.calls.adapters.qwen import QwenOmniRealtime
from nora.calls.app.host_call import Limits
from nora.calls.domain.speech import SpeechModel
from nora.web.v1 import LineRoute

#: What the page tells its person of whom a call's sound and pictures go to.
_PROVIDERS = {"google": "Google", "qwen": "Alibaba Cloud"}


def door(
    cfg: Any, *, may_write: Callable[[str], Awaitable[bool]], session: aiohttp.ClientSession,
) -> DoorCalls:
    """Live calls as the public door offers them, to nobody while they are off."""
    settings = cfg.live_call
    offer = CallOfferItem(
        id="call", provider=_PROVIDERS[settings.provider], knows_faces=settings.recognition,
        quiet_seconds=round(settings.quiet_seconds),
        longest_seconds=round(settings.longest_seconds),
    ) if settings.enabled else None
    return DoorCalls(offer, frozenset(settings.people), may_write, session,
                     host_url=settings.host_url,
                     credential=cfg.credentials.get(settings.door_credential_env, ""))


def passes(
    settings: Any, *, engine: Any, access: Any, policy: Any, records: Any, metrics: Any,
    owe: Callable[..., Awaitable[None]], may_write: Callable[[str], Awaitable[bool]],
    watching: Any = None, **parts: Any,
) -> LineRoute:
    """The main process's end of every call, for its private door; closed while calls are off.
    `parts` are what a pass is made of besides (`nora.engagement.live.LivePasses`)."""
    from nora.calls.adapters.pass_line import PassLines, closed_route

    if not settings.enabled:
        return closed_route()
    from nora.calls.adapters.requests import CallRequests
    from nora.engagement.live import LivePasses
    from nora.engagement.portal_records import portal_owners
    from nora.infra.sql.room_holds import SqlRoomHolds
    from nora.infra.sql.spoken_lines import SqlSpokenLines
    from nora.infra.sql.transcript_history import SqlTranscriptHistory
    from nora.platform.portal import NORA_ON_PORTAL

    history, people = SqlTranscriptHistory(engine), frozenset(settings.people)

    async def may_call(person_id: str) -> bool:
        return person_id in people and await may_write(person_id)

    return PassLines(
        LivePasses(
            access=access, policy=policy, records=records, portal_lines=history,
            lines=SqlSpokenLines(records, engine, nora_sender=NORA_ON_PORTAL),
            holds=SqlRoomHolds(engine), metrics=metrics, model=settings.model,
            may_call=may_call, **parts),
        CallRequests(engine, owe=owe, lines=history,
                     owners=functools.partial(portal_owners, access)),
        model=settings.model, watching=watching).route()


def host(
    settings: Any, *, credential: str, session: aiohttp.ClientSession,
    counted: Callable[..., None], google: Any = None, api_key: str = "",
) -> LineRoute:
    """The call host's own line, for its door."""
    model: SpeechModel
    if settings.provider == "qwen":
        model = QwenOmniRealtime(
            session=session, api_key=api_key, location=settings.location,
            model=settings.model, voice=settings.voice)
    else:
        model = GeminiLive(
            session=session, credentials=google, project=google.project_id,
            location=settings.location, model=settings.model, voice=settings.voice,
            language=settings.language)
    return CallHost(
        session=session, nora_url=settings.nora_url, credential=credential,
        model=model,
        limits=Limits(quiet=settings.quiet_seconds, notice=settings.notice_seconds,
                      longest=settings.longest_seconds),
        counted=counted).route()
