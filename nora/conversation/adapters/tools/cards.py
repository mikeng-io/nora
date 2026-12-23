"""How Nora puts a card beside her words: one more argument of `message_send`, in a turn of the
portal room and only while `[cards]` is on. Off, the tool is the same object it was."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Annotated, Any

from nora.agent.toolkit.results import _record
from nora.conversation.app.cards import CardFault, CardMaker
from nora.documents import card_prompt
from nora.domain.cards import card_record, card_words
from nora.domain.lineage import PORTAL

CARD_ARGUMENT = Annotated[
    dict[str, Any] | str | None,
    "Optional card shown under the text, as one JSON object: options side by side, a plan, a "
    "chart, pictures, or the way to a thread, person or document. Send {} once to read its "
    "blocks first; nothing is sent then. The text must read complete without it.",
]

_REPAIR = (
    "Nothing was sent. Correct the card and send the message again, or send the text without it. "
    "If the next card is refused too, the text goes out without one."
)
_BLOCKED = "a guard blocked what the card says; leave out internal text and identifiers"
_LINK = "a document link no tool gave you; use an Open block with the document_id"


class CardDesk:
    """The cards of one turn. She may repair a refused one once; then her words go alone."""

    def __init__(self, deps: Any) -> None:
        from nora.memory import shown_record

        self._deps = deps
        self._told = self._refused = False
        tagger = deps.room.tagger
        self._maker = CardMaker(
            ground=deps.cards, shown=shown_record, platform=PORTAL,
            conversation_id=deps.bound_conversation_id,
            person_id=None if tagger is None else tagger.person_id,
            person_names=deps._route_person_names,
            live_addresses=lambda: frozenset(deps._disclosed_live_addresses))

    async def beside(self, text: str, raw: Any) -> tuple[dict[str, Any] | None, dict | None]:
        """What the line keeps of the card, or None for the text alone; and an answer to give her
        instead of sending."""
        if raw in ({}, "", "{}") and not self._told:
            self._told = True
            return None, {"status": "refused", "blocks": card_prompt(),
                          "note": "Nothing was sent. Write the card in these blocks and send the "
                                  "message again."}
        made = await self._maker.make(raw)
        if not isinstance(made, CardFault):
            fault = self._deps.deliverer.card_fault(text, card_words(made.spec))
            if not fault:
                return card_record(made), None
            made = CardFault((_LINK if fault == "document_link" else _BLOCKED,))
        if made.reasons and not self._refused:
            self._refused = True
            return None, {"status": "refused", "note": _REPAIR, "card": list(made.reasons)}
        return None, None


def with_cards(
    deps: Any, message_send: Callable[..., Awaitable[dict]],
    act: Callable[..., Awaitable[dict]],
) -> Callable[..., Awaitable[dict]] | None:
    """`message_send` with a card, or None for a turn that offers none. `act` takes the same
    arguments and `record`."""
    called = not (deps.fire_turn or deps.dream_adaptor or deps.subagent_job)
    if deps.cards is None or not called or deps.room is None or deps.room.platform != PORTAL:
        return None
    desk, plain = CardDesk(deps), inspect.signature(message_send)

    @wraps(message_send)
    async def carrying(*args: Any, card: Any = None, **kwargs: Any) -> dict:
        given = plain.bind(*args, **kwargs).arguments
        if card is None:
            return await act(**given)
        text = given.get("text")
        if given.get("room") is not None or not isinstance(text, str) or not text.strip():
            _record(deps.metrics, "message_send", "refused", reason="card_without_text")
            return {"status": "refused",
                    "note": "A card goes under a text sent here. Send the text with it."}
        record, answer = await desk.beside(text, card)
        if answer is not None:
            _record(deps.metrics, "message_send", "refused", reason="card")
            return answer
        result = await act(**given, record=record)
        if record is None and result.get("status") == "ok":
            return {**result, "note": "The text was sent without its card, which could not be "
                                      "used. Do not say that a card was sent."}
        return result

    carrying.__annotations__ = {**message_send.__annotations__, "card": CARD_ARGUMENT}
    carrying.__signature__ = plain.replace(parameters=[  # type: ignore[attr-defined]
        *plain.parameters.values(),
        inspect.Parameter("card", inspect.Parameter.KEYWORD_ONLY, default=None,
                          annotation=CARD_ARGUMENT)])
    return carrying
