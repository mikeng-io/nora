"""Apply the unit inventory and the independent law check to a lesson or learned skill."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime

from nora.domain.doctrine_check import CheckSubject, LawRule, Tension
from nora.memory.domain.admission import Admitted, Refusal
from nora.memory.domain.admission_ports import AdmissionStore, LessonChecker, TensionWriter
from nora.memory.domain.admission_proposals import CreateClaim, PassContext, RowFacts
from nora.memory.domain.lesson_admission import lesson_inventory_refusal
from nora.memory.domain.skill_admission import (
    DeedRecord,
    SkillRules,
    skill_content,
    skill_evidence_refusal,
    skill_inventory_refusal,
)


class LessonReview:
    def __init__(self, checker: LessonChecker, tensions: TensionWriter) -> None:
        self._checker = checker
        self._tensions = tensions

    async def review(
        self, store: AdmissionStore, body: str, citations: tuple[str, ...],
        base: str | None, evidence_at: datetime | None, context: PassContext,
    ) -> Refusal | tuple[LawRule, ...]:
        inventory = await store.lesson_inventory(context.unit)
        try:
            law = self._checker.rules()
        except Exception:  # noqa: BLE001 - unclassifiable law fails closed
            return Refusal("check_unavailable", "content")
        if reason := lesson_inventory_refusal(body, inventory, law, base, evidence_at):
            return Refusal(reason, "content")
        return await self.judge(body, citations, context, "lesson")

    async def judge(
        self, text: str, citations: tuple[str, ...], context: PassContext, subject: CheckSubject,
    ) -> Refusal | tuple[LawRule, ...]:
        """The independent check, failing closed; a conflict is recorded as a tension."""
        try:
            verdict, checked_law = await (
                self._checker.judge(text) if subject == "lesson"
                else self._checker.judge(text, subject=subject)
            )
        except Exception:  # noqa: BLE001 - checker errors fail closed
            return Refusal("check_unavailable", "content")
        if verdict.outcome == "consistent":
            return checked_law
        if verdict.outcome != "conflict" or verdict.rule is None:
            return Refusal("check_unavailable", "content")
        rule = verdict.rule
        await self._tensions.record(Tension(
            unit=context.unit, source=subject, doctrine_file=rule.file,
            doctrine_line=rule.line, doctrine_text=rule.text, would_have_said=text,
            citations=tuple(dict.fromkeys(citations)), why=verdict.why,
            written_at=int(datetime.now(UTC).timestamp() * 1000), established_by=context.pass_id,
            instruction_sha256=context.rev_instruction or None, model=context.model or None,
            check_model=self._checker.model,
        ))
        return Refusal("loosens_law", "content")


class SkillReview:
    """Code admits what it can check of a learned skill, then the lesson check reads the rest."""

    def __init__(self, lessons: LessonReview, rules: Callable[[], SkillRules]) -> None:
        self._lessons = lessons
        self._rules = rules

    async def review(
        self, store: AdmissionStore, data: CreateClaim, choice: Admitted,
        rows: Mapping[str, RowFacts], context: PassContext,
        is_member: Callable[[str, str], Awaitable[bool]],
    ) -> Refusal | tuple[LawRule, ...]:
        skill = skill_content(data.content)
        if skill is None:
            return Refusal("invalid_skill", "content")
        try:
            rules = self._rules()
        except Exception:  # noqa: BLE001 - an unreadable catalogue fails closed
            return Refusal("check_unavailable", "content")
        evidence = tuple(rows[ref] for ref in dict.fromkeys(data.citations))
        deeds = await store.skill_deeds(
            context.unit, tuple(row.id for row in evidence if row.table == "graph_deed"),
            context.clock,
        )
        deeds = {key: await _asked_by_member(deed, context.unit, is_member)
                 for key, deed in deeds.items()}
        if found := skill_evidence_refusal(skill, evidence, deeds, min_deeds=rules.min_deeds):
            return Refusal(*found)
        inventory = await store.skill_inventory(context.unit)
        if reason := skill_inventory_refusal(
            skill, inventory, rules, choice.held_lesson, choice.lesson_evidence_at,
        ):
            return Refusal(reason, "content")
        return await self._lessons.judge(skill.checked_text(), data.citations, context, "skill")


async def _asked_by_member(
    deed: DeedRecord, unit: str, is_member: Callable[[str, str], Awaitable[bool]],
) -> DeedRecord:
    """An answer counts only for an active member's request; an achieved intention still counts."""
    if deed.requester is None or await is_member(deed.requester, unit):
        return deed
    return replace(deed, counts=deed.achieved_for is not None, request=deed.achieved_for,
                   requester=None)
