"""Route declaration for `voice` `call-offers`: whether the person who asks may call Nora, and what
they should know before they do (docs/design/voice/live-call.md «What leaves the house»)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.voice.call_offers")

_SOURCE = "voice.call-offers"
_SCOPE = Scope(kind=ScopeKind.SELF)


class CallOfferItem(BaseModel):
    """What a call is, for a person who may start one."""

    id: str = Field(description="Always `call`: there is one.")
    provider: str = Field(description="Who hears the call beside Nora: its voice, and the "
                                      "camera's pictures while it is on, are sent there.")
    knows_faces: bool = Field(description="Whether she knows people in the camera's picture.")
    quiet_seconds: int = Field(description="A call ends by itself after so long without a word.")
    longest_seconds: int = Field(description="A call ends by itself after so long.")


def call_offers_route(
    offer: CallOfferItem | None, *, may_call: Callable[[str], Awaitable[bool | None]],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> CollectionRoute[CallOfferItem]:
    """Declare `voice` `call-offers`: one item for a person who may call, none for another."""

    async def _list(request: ReadRequest) -> Read[Page[CallOfferItem]]:
        person = request.caller.person_id
        allowed: bool | None = False
        by_hand = request.caller.client_sign_in_id is None  # a call starts by a press
        if offer is not None and person is not None and by_hand:
            try:
                allowed = await may_call(person)
            except Exception as exc:  # noqa: BLE001 — never log whose
                log.error("call offer unavailable: %s", type(exc).__name__)
                allowed = None
        if allowed is None:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=clock(),
                        source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)
        items = (offer,) if allowed and offer is not None else ()
        return Read(outcome=ReadOutcome.OK, payload=Page(items=items, order="id"),
                    observed_at=clock(), source=_SOURCE, scope=_SCOPE)

    return CollectionRoute(
        contract=ContractName.VOICE, collection="call-offers", stable_name="call_offers",
        summary="Tell whether the caller may talk with Nora in a live call.",
        item_type=CallOfferItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        description="One item for a person who may start a live call at `/v1/voice/calls`, and "
        "none for anybody else, or while calls are off.",
    )
