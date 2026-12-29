"""Parse reflection's inferred proposals before admission checks graph facts."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from datetime import date
from typing import Literal, NotRequired, TypedDict, get_args
from uuid import uuid4

from nora.domain.acquaintances import SAME_PERSON
from nora.domain.prompt import HKT
from nora.domain.time_text import read_time
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateClaim,
    CreateEntity,
    Link,
    LinkThings,
    PassContext,
    Retire,
    Revise,
    Scope,
    Thing,
)
from nora.memory.domain.claim_parts import claim_parts, stated_parts
from nora.memory.domain.comes_back import RepeatsInput, read_repeats
from nora.memory.domain.events import PartOfDay
from nora.memory.domain.graph import Confidence, Grade, Reasoning
from nora.memory.domain.operation_fields import (
    AboutInput,
    InvalidFieldError,
    _ids,
    _instant,
    _string,
    about_links,
)
from nora.memory.domain.revisions import read_revision
from nora.memory.domain.row_header import without_row_header
from nora.memory.domain.skill_admission import LEARNED_PARTS, SKILL_PART, stored_skill

Sort = Literal["plan", "question", "ongoing", "noticed"]
#: What an entry is made for. It is asked each time: a person's is closed to them once they join.
Entry = Literal["person", "place", "game", "subject"]
GraphOperationName = Literal[
    "create_entity", "create_claim", "add_edge", "link_things", "revise", "retire",
]
WAKE_OPERATIONS: frozenset[GraphOperationName] = frozenset(get_args(GraphOperationName))


class ProposalEvidence(TypedDict):
    basis: str
    scope: Scope
    citations: tuple[str, ...]
    reasoning: str
    confidence: str


class EvidenceInput(TypedDict):
    citations: list[str]
    reasoning: Reasoning
    confidence: Confidence


class EntityInput(EvidenceInput):
    op: Literal["create_entity"]
    what: Entry
    name: str
    aliases: NotRequired[list[str]]
    ref: NotRequired[str]


class SkillInput(TypedDict):
    name: str
    when_to_load: str
    tools: list[str]


class PlaceInput(TypedDict):
    name: str
    town: NotRequired[str]


class ClaimFields(EvidenceInput):
    part: Literal["fact", "trait", "guess", "situation", "lesson", "skill"]
    content: str
    title: NotRequired[str]
    summary: NotRequired[str]
    attribute: NotRequired[str]
    value: NotRequired[str]
    sort: NotRequired[Sort]
    skill: NotRequired[SkillInput]
    prediction: NotRequired[str]
    window_end: NotRequired[str]
    valid_from: NotRequired[str]
    valid_to: NotRequired[str]
    part_of_day: NotRequired[PartOfDay]
    places: NotRequired[list[PlaceInput]]
    due: NotRequired[str]
    owed_by: NotRequired[str]
    owed_to: NotRequired[str]
    repeats: NotRequired[RepeatsInput]
    about: NotRequired[list[AboutInput]]


class ClaimInput(ClaimFields):
    op: Literal["create_claim"]
    apart: NotRequired[str]
    ref: NotRequired[str]


WAKE_PARTS = get_args(ClaimFields.__annotations__["part"])
REVIEW_PARTS = ("grade",)


class GradeInput(EvidenceInput):
    op: Literal["create_claim"]
    part: Literal["grade"]
    grade: Grade
    target: str
    content: str


class ReviseClaimInput(ClaimFields):
    op: Literal["revise"]
    base: str


class RetireClaimInput(EvidenceInput):
    op: Literal["retire"]
    base: str
    confirmed_by: NotRequired[str]


class EdgeInput(EvidenceInput):
    op: Literal["add_edge"]
    type: Literal["about", "draws_on", "cites"]
    source: str
    target: str


class ThingInput(TypedDict):
    what: Literal["place", "game", "subject"]
    name: str
    aliases: NotRequired[list[str]]


class ThingsInput(TypedDict):
    op: Literal["link_things"]
    source: str
    things: list[ThingInput]


#: A talk is about a few things; more are the nouns in it.
MOST_THINGS = 8

GraphOperation = (
    EntityInput | ClaimInput | ReviseClaimInput | RetireClaimInput | EdgeInput | ThingsInput)
GraphProposal = CreateEntity | CreateClaim | AddEdge | LinkThings | Revise | Retire
_KEYS = {
    "create_entity": EntityInput.__annotations__.keys(),
    "create_claim": ClaimInput.__annotations__.keys(),
    "revise": ReviseClaimInput.__annotations__.keys(),
    "retire": RetireClaimInput.__annotations__.keys(),
    "add_edge": EdgeInput.__annotations__.keys(),
    "link_things": ThingsInput.__annotations__.keys(),
}


def operation_refs(
    operations: Iterable[object], allowed: Collection[GraphOperationName],
) -> dict[str, str]:
    """Reserve local names, with duplicate names unresolved."""
    refs: dict[str, str] = {}
    for operation in operations:
        if (isinstance(operation, Mapping) and (op := operation.get("op")) in (
            "create_entity", "create_claim",
        ) and op in allowed):
            ref = operation.get("ref")
            if isinstance(ref, str) and ref.strip():
                kind = "entity" if op == "create_entity" else "claim"
                refs[ref] = "" if ref in refs else f"{kind}:{uuid4().hex}"
    return refs


def parse_graph_operation(
    raw: object, context: PassContext, allowed: Collection[GraphOperationName],
    topics: Mapping[str, str], *, parts: Collection[str] = WAKE_PARTS,
) -> GraphProposal | Refusal:
    if not isinstance(raw, Mapping):
        return Refusal("invalid_field", "op")
    op = raw.get("op")
    if not isinstance(op, str) or op not in allowed:
        return Refusal("invalid_field", "op")
    is_grade = op == "create_claim" and parts == REVIEW_PARTS
    keys = GradeInput.__annotations__ if is_grade else _KEYS[op]
    unexpected = next((key for key in raw if key not in keys), None)
    if unexpected is not None:
        return Refusal("invalid_field", str(unexpected))

    try:
        if op == "link_things":
            # It says what a talk names, which the talk itself shows.
            return LinkThings(
                id=f"edge:{uuid4().hex}", basis="inferred", scope=Scope(context.unit),
                source=_string(raw, "source"), things=_things(raw.get("things")))
        if "citations" not in raw:
            raise InvalidFieldError("citations")
        shared: ProposalEvidence = {
            "basis": "inferred",
            "scope": Scope(context.unit, exposure=None),
            "citations": _ids(raw, "citations"),
            "reasoning": _string(raw, "reasoning"),
            "confidence": _string(raw, "confidence"),
        }
        ref = _string(raw, "ref") if "ref" in raw else None
        if ref is not None and not topics.get(ref):
            raise InvalidFieldError("ref")
        if op == "create_entity":
            if (what := _string(raw, "what")) not in get_args(Entry):
                raise InvalidFieldError("what")
            return CreateEntity(
                **shared, id=topics[ref] if ref is not None else f"entity:{uuid4().hex}",
                name=_string(raw, "name"), aliases=_ids(raw, "aliases"), person=what == "person",
            )
        if op == "add_edge":
            kind = _string(raw, "type")
            if kind not in ("about", "draws_on", "cites"):
                raise InvalidFieldError("type")
            target = _string(raw, "target")
            return AddEdge(
                **shared, id=f"edge:{uuid4().hex}", type=kind,
                source=_string(raw, "source"), target=topics.get(target, target),
            )
        if op == "retire":
            confirmed_by = _string(raw, "confirmed_by") if "confirmed_by" in raw else None
            return Retire(
                **shared, id=f"claim:{uuid4().hex}", base=_string(raw, "base"),
                expected_kind="claim", confirmed_by=topics.get(confirmed_by or "", confirmed_by),
            )
        part = _string(raw, "part")
        if part in LEARNED_PARTS and context.occasion != "wake":
            return Refusal("occasion_basis", "basis")
        if part not in parts:
            raise InvalidFieldError("part")
        if ("skill" in raw) != (part == SKILL_PART):
            raise InvalidFieldError("skill")
        graph_id = topics[ref] if ref is not None else f"claim:{uuid4().hex}"
        if part == "grade":
            return CreateClaim(
                **shared, id=graph_id, part=part, content=_string(raw, "content"),
                grade=_string(raw, "grade"),
                links=(Link(type="grades", source=graph_id, target=_string(raw, "target"),
                            basis="inferred", reasoning=shared["reasoning"],
                            confidence=shared["confidence"]),),
            )
        body = without_row_header(_string(raw, "content"))
        content: object = _skill_content(raw["skill"], body) if part == SKILL_PART else body
        raw, unnamed = read_revision(raw) if op == "revise" else (raw, frozenset())
        said = stated_parts(raw, part) if op == "revise" else claim_parts(raw, part)
        # The reflection loop alone may say it: whoever only names what is held never links two.
        links_two = part == "fact" and (
            str(raw.get("attribute")).strip().lower() == SAME_PERSON)
        if links_two and said.value is None:
            said = replace(said, value=said.title or "the same person")
        claim = CreateClaim(
            **shared, id=graph_id, part=part, content=content,
            prediction=_string(raw, "prediction") if "prediction" in raw else None,
            window_end=_instant(raw, "window_end"),
            valid_from=_instant(raw, "valid_from"), valid_to=_instant(raw, "valid_to"),
            links=about_links(raw, graph_id, topics), replace_about="about" in raw,
            title=said.title, summary=said.summary,
            attribute=SAME_PERSON if links_two else said.attribute,
            value=said.value, sort=said.sort, part_of_day=said.part_of_day,
            places=said.places, owed_by=said.owed_by, owed_to=said.owed_to,
            due=_due(raw) if part == "situation" else None,
            repeats=read_repeats(raw) if part == "fact" else None,
            apart="apart" in raw and bool(_string(raw, "apart")), unnamed=unnamed,
        )
        return Revise(base=_string(raw, "base"), replacement=claim) if op == "revise" else claim
    except InvalidFieldError as exc:
        return Refusal("invalid_field", str(exc))


def _things(raw: object) -> tuple[Thing, ...]:
    if not isinstance(raw, list) or not 0 < len(raw) <= MOST_THINGS:
        raise InvalidFieldError("things")
    kinds = get_args(ThingInput.__annotations__["what"])
    try:
        for one in raw:
            if (not isinstance(one, Mapping) or one.get("what") not in kinds
                    or not one.keys() <= ThingInput.__annotations__.keys()):
                raise InvalidFieldError("things")
        return tuple(Thing(_string(one, "name").strip(), _ids(one, "aliases"),
                           game=one["what"] == "game") for one in raw)
    except InvalidFieldError as exc:
        raise InvalidFieldError("things") from exc


def _due(raw: Mapping[str, object]) -> date | None:
    # The day alone, also of a deadline that was given with its hour. One that cannot be read goes
    # back to its writer: left out, it would take the held day away.
    if raw.get("due") in (None, ""):
        return None
    at = read_time(raw["due"])
    # At either end of the calendar there is no day beside it to count to.
    if at is None or at.year in (date.min.year, date.max.year):
        raise InvalidFieldError("due")
    return at.astimezone(HKT).date()


def _skill_content(raw: object, body: str) -> dict[str, object]:
    """The skill's stored content; its form is judged by admission, which refuses it typed."""
    if not isinstance(raw, Mapping) or set(raw) != set(SkillInput.__annotations__):
        raise InvalidFieldError("skill")
    return stored_skill(raw["name"], raw["when_to_load"], body, raw["tools"])
