"""Ask the access contract whom one platform's bridge may answer, from the managed grants."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING
from urllib.parse import unquote

from nora.domain.access_contract import Action
from nora.domain.admitted_senders import EVERY_SENDER, AdmittedSenders, SendersUnreadableError
from nora.domain.managed import (
    AUTHORITY_BLOCKED,
    AccessQuestion,
    CheckResult,
    Verdict,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind

if TYPE_CHECKING:
    from nora.people.app.managed_authority import AuthorityService
    from nora.policy import Policy

#: The store was read, and it says that this one person's access is being changed.
_CHANGING = frozenset({AUTHORITY_BLOCKED, "identity-publication-pending"})


def _may(answer: CheckResult) -> bool:
    if answer.verdict is Verdict.UNAVAILABLE and answer.detail not in _CHANGING:
        raise SendersUnreadableError("grants-unavailable")
    return answer.allowed


def _ids(accounts: Mapping[str, Collection[str]], people: Collection[str]) -> tuple[str, ...]:
    return tuple(sorted({value for person in people for value in accounts[person]}))


async def admitted_senders(
    authority: AuthorityService, policy: Policy, platform: str,
    accounts: Mapping[str, Collection[str]],
) -> AdmittedSenders:
    """`accounts`: the platform ids of everybody bound there, suspended people too: in a room open
    to anyone they are the ones to leave out."""
    people = sorted(accounts)
    rooms = [room for room in policy.rooms() if room.platform == platform]
    questions = [
        AccessQuestion(Scope(ScopeKind.ROOM, room_scope_id(platform, room.primary_id)),
                       person, Action.SPEAK)
        for room in rooms for person in (None, *people)]
    primary = policy.registry.primary_unit()
    if primary is not None:
        unit = Scope(ScopeKind.UNIT, unquote(primary.key))
        questions += [AccessQuestion(unit, person, Action.DIRECT) for person in people]
    answers = iter([_may(answer) for answer in await authority.check_many(questions)])
    speak: dict[str, tuple[str, ...]] = {}
    for room in rooms:
        anyone = next(answers)
        allowed = [person for person in people if next(answers)]
        # «Everybody» cannot say «but not this one», so one refused person makes it a list.
        everybody = anyone and len(allowed) == len(people)
        speak[room.primary_id] = (EVERY_SENDER,) if everybody else _ids(accounts, allowed)
    direct = [person for person in people if next(answers)] if primary is not None else []
    return AdmittedSenders(rooms=speak, direct=_ids(accounts, direct))
