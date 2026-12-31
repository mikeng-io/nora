"""Route declarations for `graph` `lessons` and the `intake` operation `correction`: the operator
reads what Nora learned in a unit, and retires what is wrong (docs/design/api/contracts.md)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidCursorError,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.values import now_utc
from nora.memory.adapters.api import ClaimListParams
from nora.memory.adapters.intake_api import _ClaimOperation
from nora.memory.app.corrections import LessonCorrections
from nora.memory.domain.lessons import (
    CorrectionRefusal,
    HeldLesson,
    Lessons,
    LessonState,
    lesson_revision,
)
from nora.memory.domain.skill_admission import skill_content
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute

log = logging.getLogger("nora.memory.lessons_api")

_LESSONS, _CORRECTIONS = "graph.lessons", "intake.corrections"
_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_OPERATOR = frozenset({CallerKind.OPERATOR})


class LessonListParams(ClaimListParams):
    """Typed query parameters for `GET /v1/graph/lessons`: the unit, as for claims, and whether
    those that hold or those that were retired are asked for."""

    state: LessonState = "live"


class LearnedSkillContent(BaseModel):
    """How to get one kind of result, as Nora wrote it down."""

    name: str
    when_to_load: str = Field(description="What it is for, by which she decides to read it.")
    body: str
    tools: list[str] = Field(description="The names of the tools it uses.")


class LessonItem(BaseModel):
    """One lesson or learned skill of a unit."""

    id: str
    unit: str
    kind: Literal["lesson", "skill"]
    state: LessonState
    text: str | None = Field(description="What a lesson says. Null for a learned skill.")
    skill: LearnedSkillContent | None = Field(description="Null for a lesson.")
    support: int | None = Field(
        description="How many outcomes spoke for it. Null while nothing was counted.")
    contradiction: int | None = Field(
        description="How many outcomes spoke against it. Null while nothing was counted.")
    cites: list[str] = Field(description="The ids of what taught it.")
    written_at: datetime = Field(description="Of a retired one, when it was retired.")
    revision: str = Field(
        description="Another one once what it says or cites or what came of it changed. A "
        "`correction` names it.")


class CorrectionOperation(_ClaimOperation):
    """Typed request body for `correction`: retires a lesson or learned skill, which is not
    learned again from what taught it. `subject` is its id and `revision` the one that was read;
    another one now refuses it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["correction"]
    revision: Annotated[str, Field(min_length=1, max_length=64)]


class CorrectionItem(BaseModel):
    """One correction, or why it retired nothing."""

    id: str
    kind: Literal["correction"]
    unit: str
    subject: str
    outcome: Literal["complete", "rejected"]
    reason: CorrectionRefusal | None = Field(
        default=None, description="Why nothing was retired. `no_such_lesson`: none of this id "
        "holds in the unit now. `stale_revision`: it changed since it was read.")
    revision: str | None = Field(
        default=None, description="With `stale_revision`, the one now.")
    recorded_at: datetime | None = Field(default=None, description="Null where it was refused.")


def _item(held: HeldLesson) -> LessonItem:
    skill = skill_content(held.content) if held.kind == "skill" else None
    return LessonItem(
        id=held.id, unit=held.unit, kind=held.kind, state=held.state,
        text=held.content if held.kind == "lesson" and isinstance(held.content, str) else None,
        skill=None if skill is None else LearnedSkillContent(
            name=skill.name, when_to_load=skill.when_to_load, body=skill.body,
            tools=list(skill.tools)),
        support=held.support, contradiction=held.contradiction, cites=list(held.cites),
        written_at=held.written_at, revision=lesson_revision(held))


def _before(cursor: str | None, asked: LessonListParams) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    data = decode_cursor(cursor)
    at, last = data.get("at"), data.get("id")
    if (data != {"v": 1, "u": asked.unit, "s": asked.state, "at": at, "id": last}
            or not isinstance(at, str) or not isinstance(last, str) or "\0" in last):
        raise InvalidCursorError("invalid lessons cursor")
    try:
        when = datetime.fromisoformat(at)
    except ValueError as exc:
        raise InvalidCursorError("invalid lessons cursor") from exc
    if when.utcoffset() != timedelta(0):
        raise InvalidCursorError("invalid lessons cursor")
    return when, last


def lessons_route(
    lessons: Lessons, *, units: Callable[[], Collection[str]],
    clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[LessonItem]:
    """Declare the read. `units` are those that are on; any other holds nothing for the reader."""

    async def _list(request: ReadRequest) -> Read[Page[LessonItem]]:
        asked, at = request.params, clock()
        if not isinstance(asked, LessonListParams):
            raise TypeError("lessons need LessonListParams")
        before, limit = _before(request.cursor, asked), request.limit or DEFAULT_PAGE_LIMIT
        if asked.unit not in units():
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=at,
                        source=_LESSONS, scope=_SCOPE)
        try:
            found = await lessons.lessons(
                (asked.unit,), state=asked.state, before=before, limit=limit + 1)
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("lessons read unavailable: %s", type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=at,
                        source=_LESSONS, scope=_SCOPE, failed_sources=(_LESSONS,), complete=False)
        shown = found[:limit]
        return Read(outcome=ReadOutcome.OK, observed_at=at, source=_LESSONS, scope=_SCOPE,
                    payload=Page(
            items=tuple(_item(one) for one in shown), order="written_at desc",
            next_cursor=None if len(found) == len(shown) else encode_cursor({
                "v": 1, "u": asked.unit, "s": asked.state, "id": shown[-1].id,
                "at": shown[-1].written_at.astimezone(UTC).isoformat()})))

    return CollectionRoute(
        contract=ContractName.GRAPH, collection="lessons", stable_name="lessons",
        summary="List the lessons and learned skills of a unit.",
        item_type=LessonItem, callers=_OPERATOR, list_handler=_list,
        query_type=LessonListParams, paged=True,
        description="What Nora learned in one unit about how to act and how to get something "
        "done, the latest first, with what taught it and what came of it; for the operator alone. "
        "A unit that is off or was never there is nothing found.")


def correction_operations_route(corrections: LessonCorrections) -> OperationRoute:
    """Declare `correction` beside the other kinds on `POST /v1/intake/operations`."""

    async def _submit(request: OperationRequest) -> OperationAnswer[CorrectionItem]:
        body = request.payload
        if not isinstance(body, CorrectionOperation):
            raise TypeError("unexpected correction payload")
        done = await corrections.correct(
            body.id, unit=body.unit, subject=body.subject, revision=body.revision)
        told = done.outcome in (OperationOutcome.COMPLETE, OperationOutcome.REJECTED)
        return OperationAnswer(
            outcome=done.outcome, observed_at=datetime.now(UTC), source=_CORRECTIONS,
            scope=_SCOPE, complete=told, failed_sources=() if told else (_CORRECTIONS,),
            payload=None if not told else CorrectionItem.model_validate({
                "id": str(body.id), "kind": body.kind, "unit": body.unit,
                "subject": body.subject, "outcome": done.outcome.value, "reason": done.reason,
                "revision": done.revision, "recorded_at": done.recorded_at}))

    async def _get(request: ReadRequest) -> Read[Any]:
        try:
            asked = UUID(request.item_id or "")
        except ValueError:  # another kind's id on the shared path
            asked = None
        done = None if asked is None else await corrections.recorded(asked)
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if done is None else ReadOutcome.OK,
            payload=None if done is None else CorrectionItem(
                id=str(asked), kind="correction", unit=done.unit, subject=done.subject,
                outcome="complete", recorded_at=done.recorded_at),
            observed_at=datetime.now(UTC), source=_CORRECTIONS, scope=_SCOPE)

    return OperationRoute(
        contract=ContractName.INTAKE, stable_name="correction_operations", callers=_OPERATOR,
        kinds=(OperationKindSpec("correction", CorrectionOperation),),
        result_type=CorrectionItem, submit_handler=_submit, get_handler=_get)
