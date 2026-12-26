"""How Nora puts a card beside her words: one more argument of `message_send`, in a turn of the
portal room and only while `[cards]` is on. Off, the tool is the same object it was."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from functools import partial, wraps
from typing import Annotated, Any

from pydantic_core import core_schema

from nora.agent.toolkit.results import _log_call, _record
from nora.agent.toolkit.transcript import _strip_media_markers
from nora.agent.unsent import UnsentWords
from nora.conversation.app.cards import CardFault, CardMaker
from nora.documents import card_prompt
from nora.domain.cards import card_record
from nora.domain.lineage import PORTAL

log = logging.getLogger("nora.tools")


class _Given:
    """Whatever she gives as a card reaches the desk, which can answer it and keep her words. The
    model is told what a card is; anything else would be refused before the tool ran."""

    @classmethod
    def __get_pydantic_core_schema__(cls, _source: Any, _handler: Any) -> Any:
        return core_schema.any_schema()

    @classmethod
    def __get_pydantic_json_schema__(cls, _schema: Any, _handler: Any) -> dict[str, Any]:
        # Text alone: a gateway in front of Gemini gives an object without named fields one of its
        # own, and then no card can be written. An object given all the same is taken.
        return {"anyOf": [{"type": "string"}, {"type": "null"}]}


CARD_ARGUMENT = Annotated[
    _Given,
    "Optional card shown under the text, one JSON object as text: options side by side, a plan, a "
    "chart, pictures, who somebody is, or the way to a thread, person or document. First send {} "
    "without a text to read its blocks; nothing is sent then. The text must read complete without "
    "it.",
]

_REPAIR = (
    "Nothing was sent. Correct the card and send the message again, or send the text without it. "
    "If the next card is refused too, or you stop here, the text goes out without one."
)
_BLOCKS = (
    "Nothing was sent. Write the card in these blocks and send the message again. If you stop "
    "here, a text you gave goes out without one."
)
_REASONS = {
    "document_link": "a document link no tool gave you; use an Open block with the document_id",
    "coordinate": "what reads as coordinates; name the public place, or round the numbers",
}
_BLOCKED = "a guard blocked what the card says; leave out internal text and identifiers"
_WITHOUT = ("The text was sent without its card, which could not be used. Do not say that a card "
            "was sent.")
_ELSEWHERE = ("It was sent without its card: a card goes only under a text sent here. Do not say "
              "that a card was sent.")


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

    def blocks(self, raw: Any) -> dict[str, Any] | None:
        """The guide to the blocks, the first time she asks for it with an empty card."""
        if self._told or raw not in ({}, "", "{}"):
            return None
        self._told = True
        return {"status": "refused", "blocks": card_prompt(), "note": _BLOCKS}

    async def _made(self, text: str, raw: Any) -> dict[str, Any] | CardFault:
        made = await self._maker.make(raw)
        if isinstance(made, CardFault):
            return made
        fault = await self._deps.deliverer.card_fault(text, made.spec)
        return CardFault((_REASONS.get(fault, _BLOCKED),)) if fault else card_record(made)

    async def beside(self, text: str, raw: Any) -> tuple[dict[str, Any] | None, dict | None]:
        """What the line keeps of the card, or None for the text alone; and an answer to give her
        instead of sending."""
        if answer := self.blocks(raw):
            return None, answer
        try:
            made = await self._made(text, raw)
        except Exception as exc:  # noqa: BLE001 — her words never wait on a card
            log.error("a card could not be judged: error=%s", type(exc).__name__)
            made = CardFault()
        if not isinstance(made, CardFault):
            return made, None
        if made.reasons and not self._refused:
            self._refused = True
            # A card written before its blocks were read cannot be repaired without them.
            guide = self.blocks({}) or {}
            return None, {**guide, "status": "refused", "note": _REPAIR,
                          "card": list(made.reasons)}
        return None, None


def with_cards(
    deps: Any, message_send: Callable[..., Awaitable[dict]],
    act: Callable[..., Awaitable[dict]],
) -> Callable[..., Awaitable[dict]] | None:
    """`message_send` with a card, or None for a turn that offers none. `act` takes the same
    arguments and `record`."""
    if deps.cards is None or deps.room is None or deps.room.platform != PORTAL:
        return None
    if deps.fire_turn or deps.dream_adaptor or deps.subagent_job:
        return None
    desk, plain = CardDesk(deps), inspect.signature(message_send)
    unsent = UnsentWords()
    if deps.deliverer is not None:
        deps.deliverer.unsent = unsent

    async def under_no_text_here(given: dict[str, Any], card: Any) -> dict:
        """No card can ever go with this call, so nothing waits on one."""
        if any(given.get(part) is not None for part in ("text", "media", "reaction")):
            result = await act(**given)
            return {**result, "note": _ELSEWHERE} if result.get("status") == "ok" else result
        if answer := desk.blocks(card):
            return answer
        _record(deps.metrics, "message_send", "refused", reason="card_without_text")
        return {"status": "refused",
                "note": "A card goes under a text sent here. Send the text with it."}

    @wraps(message_send)
    async def carrying(*args: Any, card: Any = None, **kwargs: Any) -> dict:
        given = plain.bind(*args, **kwargs).arguments
        text = given.get("text")
        here = isinstance(text, str) and bool(text.strip()) and all(
            given.get(part) is None for part in ("room", "media", "reaction"))
        if card is None or not here:
            result = await (act(**given) if card is None else under_no_text_here(given, card))
            if here and result.get("status") == "ok":
                unsent.said(text)
            return result
        # Kept before the card is judged: a turn that ends meanwhile still has her words.
        unsent.keep(text, partial(act, **given), answers=not given.get("heads_up"))
        record, answer = await desk.beside(_strip_media_markers(text), card)
        if answer is not None:
            _log_call("message_send", "refused", reason="card")
            return answer
        unsent.drop(text)
        result = await act(**given, record=record)
        if result.get("status") != "ok":
            return result
        unsent.said(text)
        return {**result, "note": _WITHOUT} if record is None else result

    carrying.__annotations__ = {**message_send.__annotations__, "card": CARD_ARGUMENT}
    carrying.__signature__ = plain.replace(parameters=[  # type: ignore[attr-defined]
        *plain.parameters.values(),
        inspect.Parameter("card", inspect.Parameter.KEYWORD_ONLY, default=None,
                          annotation=CARD_ARGUMENT)])
    return carrying
