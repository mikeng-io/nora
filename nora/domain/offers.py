"""An offer: a fixed set of options Nora puts to named people about one open intention, and the
picks that answer it (docs/design/web/cards.md). Offer and picks are observations of one object,
folded into its head as a poll's votes are."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from nora.domain.observation_payload import ObservationPayload, Operation

QUESTION_MAX = 300
LABEL_MAX = 100
OPTIONS_MIN, OPTIONS_MAX = 2, 10
ASKED_MAX = 20
#: A choice between options Nora wrote, or whether each person comes, with fixed options.
OfferKind = Literal["choice", "invitation"]
OFFER_KINDS: tuple[str, ...] = get_args(OfferKind)
INVITATION = (("going", "going"), ("maybe", "maybe"), ("no", "no"))
#: The head's field an intention's condition reads: everyone asked has picked.
ANSWERED = ("source_state", "answered")


@dataclass(frozen=True)
class OfferPayload(ObservationPayload):
    """The offer itself, or one pick: `picked` with its label, by whoever `asked` then names. A
    pick repeats the question and names the option in words, so its item reads on its own."""

    offer: str = ""  # which `OfferKind`; empty on a pick
    question: str = ""
    options: tuple[tuple[str, str], ...] = ()
    #: Whom the offer is put to; on a pick, the ids it was put to that are the person's.
    asked: tuple[str, ...] = ()
    close_ms: int | None = None
    picked: str = ""
    label: str = ""
    kind: str = field(default="offer", init=False)

    def validate(self, operation: Operation) -> None:
        if not self.asked:
            raise ValueError("an offer and a pick name whom it was put to")
        if operation == "create" and not (
            self.question and self.options and self.offer in OFFER_KINDS
        ):
            raise ValueError("an offer has a kind, a question and options")
        if operation == "revise" and not (self.question and self.picked and self.label):
            raise ValueError("a pick names its question and its option")

    def to_dict(self) -> dict[str, Any]:
        return {
            "offer": self.offer, "question": self.question, "asked": list(self.asked),
            "close_ms": self.close_ms,
            "options": [{"ref": ref, "label": label} for ref, label in self.options],
            "picked": self.picked, "label": self.label,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> OfferPayload:
        return cls(
            offer=str(d.get("offer") or ""), question=str(d.get("question") or ""),
            options=tuple((str(o["ref"]), str(o["label"])) for o in d.get("options") or ()),
            asked=tuple(map(str, d.get("asked") or ())), close_ms=d.get("close_ms"),
            picked=str(d.get("picked") or ""), label=str(d.get("label") or ""))


def offer_state() -> dict[str, Any]:
    return {"offer": "", "question": "", "options": [], "asked": [], "close_ms": None,
            "picks": {}, "answered": False}


def apply_offer(
    state: Mapping[str, Any], payload: OfferPayload, actor: str, at_ms: int | None,
) -> dict[str, Any]:
    """The head after one observation: the offer never changes, and a person's latest pick
    stands in place of their earlier one."""
    if payload.offer:
        body = payload.to_dict()
        state = {**state, **{key: body[key] for key in (
            "offer", "question", "options", "asked", "close_ms")}}
    picks = dict(state["picks"])
    if payload.picked:
        picks |= {person: {"by": actor, "option": payload.picked, "at_ms": at_ms}
                  for person in payload.asked}
    asked = state["asked"]
    return {**state, "picks": picks,
            "answered": bool(asked) and all(person in picks for person in asked)}


def offer_summary(payload: OfferPayload, actor: str) -> str:
    """One line for a pass: people by id, options by their words."""
    if payload.picked:
        return f"{actor} picked “{payload.label}” for “{payload.question}”"
    labels = ", ".join(f"“{label}”" for _, label in payload.options)
    return f"put to {', '.join(payload.asked)}: “{payload.question}” {labels}"


def offer_standing(state: Mapping[str, Any]) -> str:
    """The folded offer for a pass: what was put to whom, and who picked which option."""
    offer = OfferPayload.from_dict(state)
    labels, picks = dict(offer.options), state.get("picks") or {}
    said = [f"{pick['by']} picked “{labels.get(pick['option'], pick['option'])}”"
            for pick in {pick["by"]: pick for pick in picks.values()}.values()]
    still = [person for person in offer.asked if person not in picks]
    return ". ".join((f"Choice {offer_summary(offer, '')}", *said,
                      *((f"No pick yet from {', '.join(still)}",) if still else ())))


def offer_problem(question: str, options: Sequence[str], asked: Sequence[str]) -> str | None:
    """What to change before this offer can be made, or None when it can."""
    if not question.strip() or len(question) > QUESTION_MAX:
        return f"Write a question of at most {QUESTION_MAX} characters."
    if not OPTIONS_MIN <= len(options) <= OPTIONS_MAX:
        return f"Give between {OPTIONS_MIN} and {OPTIONS_MAX} options."
    if any(not option.strip() or len(option) > LABEL_MAX for option in options):
        return f"Give every option between 1 and {LABEL_MAX} characters."
    if len({option.strip().casefold() for option in options}) != len(options):
        return "Make every option different."
    if not 1 <= len(asked) <= ASKED_MAX:
        return f"Name between 1 and {ASKED_MAX} people."
    return None
