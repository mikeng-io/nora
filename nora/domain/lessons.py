"""Unit practices learned from repeated outcomes. Supply all evidence to the pure checks so
refusals can be reproduced independently of storage.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from nora.domain.culture import (
    Citable,
    Episode,
    Refusal,
    RoomMessage,
    check_revision,
)

__all__ = [
    "ECHO_COVERAGE",
    "ECHO_GRAM",
    "LESSONS_OUTCOMES",
    "LESSON_BODY_MAX_CHARS",
    "LESSON_BODY_MIN_CHARS",
    "LESSON_MAX_ACTIVE",
    "LESSON_MIN_EPISODES",
    "LESSON_REFUSALS",
    "LESSON_UNIT_MAX_CHARS",
    "NAMES_HER",
    "CharacterRoom",
    "Lesson",
    "LessonConflictError",
    "LessonEvidenceView",
    "LessonRevision",
    "UnitKey",
    "check_lesson",
    "echoes",
    "evidence_ceiling",
    "is_correction",
    "normalized_lesson_length",
]

#: Allow headroom above typical Cantonese output because a tight refusal cap makes writes
#: unreliable. Active lessons cost context on every turn.
LESSON_BODY_MAX_CHARS = 400

#: Require enough normalized characters for overlapping runs because punctuation and short
#: fragments evade echo checks.
LESSON_BODY_MIN_CHARS = 12


@dataclass(frozen=True)
class CharacterRoom:
    """An absorbed room whose messages can supply lesson evidence."""

    key: str
    platform: str
    label: str


@dataclass(frozen=True)
class UnitKey:
    """A unit and its evidence rooms in policy order."""

    unit: str
    rooms: tuple[CharacterRoom, ...]


class LessonConflictError(Exception):
    """The lesson's head moved between a writer's read and its append (the
    operator retired it, or another writer revised it): the write was judged
    against a head that is no longer the head, so it is not made."""

#: Keep the distinct episode floor even on sparse wakes because a lesson changes future
#: behavior.
LESSON_MIN_EPISODES = 3

#: `nora_lessons_session_total`'s `outcome`: `written` and `retired` count
#: `lesson_write` / `lesson_retire` calls that landed in a live Cognition
#: session, and `decayed` a lesson retired by code at its horizon.
LESSONS_OUTCOMES = frozenset({"written", "retired", "decayed"})

#: Active lessons a unit holds at once, and the characters they hold together.
LESSON_MAX_ACTIVE = 12
LESSON_UNIT_MAX_CHARS = 2_400

#: Compare overlapping letter and digit runs after case folding so punctuation, spacing and
#: wrapping cannot hide echoes across scripts.
ECHO_GRAM = 5
ECHO_COVERAGE = 0.8

#: Report actionable write or retirement refusals, including self-only evidence and length
#: violations.
LESSON_REFUSALS = frozenset({
    "empty", "too_long", "uncited", "unresolved_citation", "echo", "thin_evidence",
    "identifier", "coordinate",
    "echoes_doctrine", "echoes_lesson", "relearn", "cap", "too_short", "conflict",
    "unknown_lesson", "not_active", "loosens_law", "check_unavailable",
})


@dataclass(frozen=True, slots=True)
class LessonRevision:
    """One revision of one lesson. `seq` counts from 1 and is the chain: the
    head is the highest."""

    id: str
    lesson_id: str
    seq: int
    body: str
    #: Record message ids (`"4812"`) and `response:<send id>` episodes, as
    #: `check_revision` accepted them.
    citations: tuple[str, ...]
    #: `active`, or `retired` (then `retired_by` names who).
    state: str
    retired_by: str | None
    #: Set on an OPERATOR retirement alone: the newest Record id the lesson was
    #: learned from or that existed when the operator retired it. A new lesson
    #: whose evidence is all at or below it is a re-learn (`check_lesson`).
    relearn_after: int | None
    #: Why this revision exists, in a sentence (a retirement's reason, a
    #: rollback's target). Free text, never rendered to a model.
    note: str | None
    written_at: int
    established_by: str
    instruction_sha256: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class Lesson:
    """A lesson and its head revision."""

    id: str
    unit: str
    created_at: int
    head: LessonRevision

    @property
    def active(self) -> bool:
        return self.head.state == "active"


@dataclass(frozen=True, slots=True)
class LessonEvidenceView:
    """Closed episodes and messages shown to this session alone define what it may cite. Render
    names and labels without exposing ids.
    """

    episodes: tuple[Episode, ...] = ()
    corrections: tuple[RoomMessage, ...] = ()
    held: tuple[Lesson, ...] = ()
    #: `L1` ... -> the lesson id, the same handles the book's verbs resolve.
    handles: Mapping[str, str] = field(default_factory=dict)
    #: person_id -> the name the render calls them by (a roster name).
    names: Mapping[str, str] = field(default_factory=dict)
    #: conversation_id -> the room's label.
    labels: Mapping[str, str] = field(default_factory=dict)
    citable: Citable = field(default_factory=Citable)
    cursor: int = 0


def _norm(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def normalized_lesson_length(text: str) -> int:
    """Count case-folded letters and digits for the minimum lesson body."""
    return len(_norm(text))


def _grams(text: str) -> frozenset[str]:
    norm = _norm(text)
    if len(norm) <= ECHO_GRAM:
        return frozenset({norm}) if norm else frozenset()
    return frozenset(norm[i:i + ECHO_GRAM] for i in range(len(norm) - ECHO_GRAM + 1))


def echoes(lesson: str, other: str) -> bool:
    """Whether `lesson` restates `other` (see `ECHO_GRAM`, `ECHO_COVERAGE`)."""
    mine = _grams(lesson)
    if not mine:
        return False
    return len(mine & _grams(other)) / len(mine) >= ECHO_COVERAGE


def _ids(citations: Iterable[str]) -> list[int]:
    return [int(m.group()) for c in citations if (m := re.search(r"\d+", c)) is not None]


def evidence_ceiling(citations: Iterable[str]) -> int:
    """The newest Record id among `citations` (0 when none): an episode is
    `response:<her send's id>`, a message is its id, and both are Record ids."""
    return max(_ids(citations), default=0)


_CITATION_DETAILS = {
    "unresolved_citation": "cite `response:<n>` from `lesson_episodes`, or a peer "
                           "reply's `n` inside `lesson_episodes` or `lesson_corrections`; "
                           "agenda and transcript messages alone are not lesson evidence",
    "echo": "every citation is one of your own messages; cite the `response:<n>` "
            "episodes that show how people responded, or did not",
    "thin_evidence": "a lesson is a pattern: cite at least {n} different "
                     "`response:<n>` episodes you were shown",
    "ids_in_body": "the lesson's text carries message numbers; keep them in "
                   "`citations` only and say the practice in words",
}


def check_lesson(
    *, body: str, citations: tuple[str, ...], citable: Citable,
    law: Sequence[str], active: Sequence[Lesson], retired_by_operator: Sequence[Lesson],
    replacing: Lesson | None,
) -> Refusal | None:
    """Return a refusal or None after the caller screens identifiers. Check active lessons and
    the evidence required to relearn retired ones.
    """
    text = body.strip()
    if not text:
        return Refusal("empty", "the lesson is empty; say what to do differently, or "
                       "do not write one")
    if len(text) > LESSON_BODY_MAX_CHARS:
        return Refusal("too_long", f"the lesson is {len(text)} characters, past the "
                       f"{LESSON_BODY_MAX_CHARS} cap; one practice, said short")
    if normalized_lesson_length(text) < LESSON_BODY_MIN_CHARS:
        return Refusal("too_short", f"the lesson is under {LESSON_BODY_MIN_CHARS} letters "
                       "and digits; say what to do differently in a clause")
    refused = check_revision(body=text, citations=citations, citable=citable)
    if refused is not None:
        # `check_revision`'s details are written for Character · Nora, who may
        # cite only episodes someone responded to. A Lessons session may cite
        # every episode it was shown (`unanswered` too), so its refusal says that instead.
        detail = _CITATION_DETAILS.get(refused.reason)
        return refused if detail is None else Refusal(refused.reason, detail.format(
            n=citable.min_episodes))
    for rule in law:
        if echoes(text, rule):
            return Refusal("echoes_doctrine", "this restates a law you already carry; a "
                           "lesson is what the law leaves open. Write what is different "
                           "in this unit, or write nothing")
    others = [lesson for lesson in active if replacing is None or lesson.id != replacing.id]
    for lesson in others:
        if echoes(text, lesson.head.body):
            return Refusal("echoes_lesson", f"this restates lesson {lesson.id} you already "
                           "hold; reinforce that one (pass its id) instead of writing it twice")
    if replacing is None:
        newest = evidence_ceiling(citations)
        for lesson in retired_by_operator:
            floor = lesson.head.relearn_after or 0
            if newest <= floor:
                return Refusal("relearn", f"the operator retired lesson {lesson.id}, and "
                               "everything you cite is no newer than that; a lesson the "
                               "operator removed is only learned again from outcomes after it")
    held = sum(len(lesson.head.body) for lesson in others)
    if replacing is None and len(others) >= LESSON_MAX_ACTIVE:
        return Refusal("cap", f"the unit holds {len(others)} lessons, the most it may; "
                       "retire one (`lesson_retire`) or reinforce one before writing another")
    if held + len(text) > LESSON_UNIT_MAX_CHARS:
        return Refusal("cap", f"the unit's lessons would hold {held + len(text)} characters, "
                       f"past the {LESSON_UNIT_MAX_CHARS} cap; retire or shorten one first")
    return None


#: «nora» as a word, any case (Postgres `~*` and Python `re` agree on this form):
#: not "ignorance", "Leonora" or "anorak". A CJK character beside it is not a
#: letter here, so «nora你» still names her.
NAMES_HER = r"(^|[^a-z])nora([^a-z]|$)"

#: Favor recall on messages addressed to Nora. False positives cost one session and misses wait
#: for the batch. The session interprets the correction.
_CORRECTION = re.compile(
    "|".join((
        # U+2019: iOS types a curly apostrophe by default, and NFKC keeps it.
        r"\b(?:don['\u2019]?t|do\s+not|never|stop|quit|no\s+need\s+to|no\s+more)\b",
        r"\btoo\s+(?:long|much|many|wordy|formal|serious|slow|often)\b",
        r"\b(?:shorter|briefer|less\s+(?:often|long|text))\b",
        r"\bnext\s+time\b",
        r"\byou\s+(?:always|keep|never)\b",
        r"唔好|咪再|咪咁|唔使|唔洗|少啲|講少|短啲|太長|太多|太囉嗦|好囉嗦|下次|你成日|你次次|你又|收聲|別再|别再|不要",
    )),
    re.IGNORECASE,
)


def is_correction(text: str | None) -> bool:
    """Whether `text` reads as an instruction about how she acts (see
    `_CORRECTION`). NFKC first, as `nora.domain.cues.cues_of` does."""
    return bool(text) and _CORRECTION.search(unicodedata.normalize("NFKC", text or "")) is not None
