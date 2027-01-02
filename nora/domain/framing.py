"""Typed builders frame the context blocks. Keep framing outside tagged blocks because adding an
opening tag changes the model input.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from nora.domain.asked_about import AboutMissing
from nora.domain.compute import DocumentReadBack
from nora.domain.models import PersonRef
from nora.domain.ports import JobResult, JobStatus
from nora.domain.prompt import escape
from nora.domain.reminders import Reminder

Entry = Literal["escaped", "carried", "joined", "system"]


def _put(value: object, how: Entry = "escaped") -> str:
    """Escape XML-unsafe input unless its provenance explicitly permits verbatim rendering."""
    if how == "escaped":
        return escape(value)
    if how == "joined" and not isinstance(value, str):
        raise TypeError(f"expected str instance, {type(value).__name__} found")
    return str(value)


def _figure(value: float, spec: str = "") -> str:
    """Refuse nonnumbers without a format spec. With .2f, format itself rejects strings."""
    if not spec and not isinstance(value, (int, float)):
        raise TypeError(f"a number is expected, not {type(value).__name__}")
    return format(value, spec)


class Header(Protocol):
    """A situation paragraph: what `Event.header` renders for a fire turn."""

    def render(self) -> str: ...


# ---- a stamp -----------------------------------------------------------------


def stamp(moment: datetime, zone: ZoneInfo) -> str:
    """A due/set time in the reader's own timezone. Local, not UTC: the rest of
    the prompt states time locally (`ClockLine`), and two clocks in one prompt
    is how she answers with the wrong hour."""
    return moment.astimezone(zone).strftime("%-d %b %H:%M")


def _name(person: PersonRef | None) -> str:
    """Escape the tagger's name or leave it blank for occasions without a requester."""
    return _put(person.name if person is not None else "")


# ---- the fire headers: one per kind of `Event` ------------------------------


@dataclass(frozen=True)
class ProactiveHeader:
    """Introduce a proactive turn and its usual silent outcome. Permission to decline belongs to
    the occasion.
    """

    rows: tuple[Reminder, ...]
    zone: ZoneInfo

    @staticmethod
    def _about(row: Reminder) -> str:
        payload = row.payload
        if isinstance(payload, Mapping) and isinstance(payload.get("note_title"), str):
            return f", about the note «{_put(str(payload['note_title']))}»"
        return ""

    def _decided(self) -> str:
        # stamp() writes the reader's own zone, never UTC.
        return "".join(
            f"- decided {stamp(row.created_at, self.zone)}, for {stamp(row.due_at, self.zone)}"
            f"{self._about(row)}\n"
            for row in self.rows
        )

    def render(self) -> str:
        return (
            "Nobody has "
            "called you — not just now, and not earlier. While reviewing what remains open here, "
            "you decided something was "
            "worth raising at about this time, and wrote yourself the note below "
            "so you would come back to it. That time has come — that is why this "
            "turn is happening, and it is the only reason.\n"
            f"{self._decided()}"
            f"The note in {_put('<message_to_consider>')} below is what you wrote to yourself: an "
            "intention, not a script, and not a fact about the room. Read what "
            "is in front of you NOW — the transcript and the graph context available "
            "for this turn — and decide again. If the thing has "
            "since been settled, or somebody already said it, or it would not "
            "help, stay silent: silence is a complete answer here, not a failure, "
            "and most turns like this one end that way. "
            "If it is still worth saying, give it the substance it needs in your own words, "
            "and never as «I set myself a reminder» or «my note says», and never "
            "in the note's own words — the note and the reminder are WHY you are "
            "here, never WHAT you have to say."
        )


@dataclass(frozen=True)
class ComputeHeader:
    """The situation paragraph for a finished compute job. It names no job: what the
    job was and how it ended is the body's (`ComputeBody`), put to her as the
    request."""

    tagger: PersonRef | None

    def render(self) -> str:
        return (
            "Nobody has "
            f"just called you. Earlier, {_name(self.tagger)} asked you for a piece "
            "of work, and it has now finished or failed — that is why this turn is "
            "happening, and it is the only reason.\n"
            "Tell them how it went, in your own words: what came back, with the link "
            "for each document if there is one, or what went wrong. Do not just "
            "repeat the raw report verbatim."
        )


@dataclass(frozen=True)
class RelayHeader:
    """Attribute relayed requests to the original requester and platform because the current
    tagger may differ.
    """

    requester: PersonRef
    from_platform: str

    def render(self) -> str:
        return (
            "Nobody here "
            f"has just called you. {_put(self.requester.name)} asked you, over on "
            f"{_put(self.from_platform)}, to pass something on to this room — "
            "that is why this turn is happening, and it is the only reason.\n"
            "Pass it on, and make it unmistakable that "
            f"{_put(self.requester.name)} said it and not you. "
            "You are carrying somebody's message, not making a remark of your own."
        )


@dataclass(frozen=True)
class LostJobHeader:
    """The situation paragraph for a job whose delivery was lost across a
    restart. It must never say the job FAILED, and says so: that is a claim about
    a container nobody looked at."""

    tagger: PersonRef | None

    def render(self) -> str:
        return (
            "Nobody has "
            f"just called you. Earlier, {_name(self.tagger)} asked you to build "
            "something and you said you were on it — then you were restarted and "
            "lost the thread of it. That is why this turn is happening, and it is "
            "the only reason.\n"
            "Own it briefly and tell them to ask again if they still want it. Do "
            "NOT say it failed and do NOT say it worked — you genuinely do not "
            "know which, and guessing either way would be a claim you cannot back."
        )


#: Each fire event kind needs exactly one header builder. An unlisted kind has no header.
FIRE_HEADERS: Mapping[str, type[Header]] = {
    "proactive": ProactiveHeader,
    "compute": ComputeHeader,
    "relay": RelayHeader,
    "compute_lost": LostJobHeader,
}


# ---- what a fire turn puts to her: the body of its `<message_to_consider>` ----------


@dataclass(frozen=True)
class RequestBody:
    """Preserve the asker's words and leave scheduling facts to the header. The enclosing block
    owns escaping.
    """

    texts: tuple[str, ...]

    def render(self) -> str:
        return "\n".join(_put(text, "joined") for text in self.texts)


@dataclass(frozen=True)
class ComputeBody:
    """Present the request and job result together. Mark unreadable documents missing and omit
    their links. The enclosing block escapes values once.
    """

    task: str
    result: JobResult
    documents: DocumentReadBack = field(default_factory=DocumentReadBack)
    #: Plain markdown from `nora.language.checkpoint_render` (mode `delivery`): where a job that
    #: STOPPED had got to, in the worker's own unchecked words. Empty for a job that finished
    #: (its report has the same sections) and for one that wrote none.
    checkpoint: str = ""
    #: Files the worker stored with `computer_export` to `keep`, as code saw it do it.
    kept_files: tuple[str, ...] = ()

    def _documents(self) -> str:
        made = "".join(
            f"\n- {_put(doc.title, 'carried')}: {_put(doc.url, 'carried')}" if doc.url
            else f"\n- {_put(doc.title, 'carried')}"
            for doc in self.documents.found
        )
        lost = ", ".join(_put(i, "carried") for i in self.documents.missing)
        kept = ", ".join(_put(f, "carried") for f in self.kept_files)
        return (
            (f"\nDocuments it made:{made}" if made else "")
            + (f"\nFiles it kept in the workspace: {kept}" if kept else "")
            + (
                "\nIt named these documents but they could not be found, so they are not "
                f"saved and have no link: {lost}" if lost else ""
            )
        )

    def _outcome(self) -> str:
        result = self.result
        if result.status is JobStatus.SUCCEEDED:
            link = f"\n{_put(result.url, 'carried')}" if result.url else ""
            return (
                f"It finished: {_put(result.report or result.summary, 'carried')}"
                f"{link}{self._documents()}"
            )
        where = (
            "\nWhat it had recorded when it stopped (its own words, not checked; what it "
            f"made is listed above):\n{_put(self.checkpoint, 'carried')}"
            if self.checkpoint else ""
        )
        return (
            f"It failed: {_put(result.error or 'no reason given', 'carried')}"
            f"{self._documents()}{where}"
        )

    def render(self) -> str:
        return f"(asked earlier) {_put(self.task, 'carried')}\n\n{self._outcome()}"


@dataclass(frozen=True)
class LostJobBody:
    """What a job lost across a restart puts to her: only the task, because
    nothing else is known. Carried, as `ComputeBody` is."""

    task: str

    def render(self) -> str:
        return f"(asked earlier) {_put(self.task, 'carried')}"


# ---- the tag prefill: header message, clock, closing line --------------------

#: Only tag turns use this opening because nobody called Nora on a fire turn. Share prefill so
#: the same escaping checks cover both paths.
TAG_HEADER = "Somebody just called you in this conversation. That is why this turn opened."

#: It states and asks nothing: a question was answered in the room, by a message.
LOOK_HEADER = (
    "Nobody has called you. People were talking in this conversation, and it has been quiet for a "
    "short while: that is why this turn opened. Their last messages are at the end of the "
    "transcript, the newest of them below. Whatever you send goes to the people of this "
    "conversation. Most turns like this one end without sending anything, and nobody is waiting. "
    "A private note for your next turn here goes into `handoff_note` alone, without text, media "
    "or reaction: then nothing is sent and the turn ends."
)

#: A live call sets no tone of its own, and what is said last is what a voice model keeps to.
LIVE_HEADER = (
    "The person here has called you, and you are talking with them aloud. From your first word to "
    "your last, talk the way the profiles above say that this person, this conversation and their "
    "unit talk."
)

#: The shared prefill closes in her own voice; the occasion decides whether
#: reading calls for a reply.
CLOSING_LINE = "Understood. I'll read the conversation as myself."

#: Describe the spoken message and where the reply goes so Nora can infer how to respond.
SPOKEN_TURN = (
    "This message was spoken aloud in the voice channel and reached you as a "
    "transcript. Your reply will be said aloud there by a voice: heard once, "
    "not read."
)


#: A request of a live call: her own words of what was asked for, over lines that are a reading.
CALL_REQUEST_TURN = (
    "They asked for this aloud in your live call with them, which goes on meanwhile. The request "
    "is in your own words from the call. Lines marked as from a live call are what was said, as "
    "heard, so a word of them may be wrong. Your answer is written here and you tell "
    "them of it in the call, so make it short and complete. What only a written message may ask "
    "for is not offered to you here: say so, and that they can write it to you."
)


@dataclass(frozen=True)
class ContextHeader:
    """Put the audience-specific opening after the clock to keep the prefix reusable."""

    situation: str

    def render(self) -> str:
        return (
            f"{_put(self.situation, 'system')}\n"
            "Your room is the conversation you are taking part in. "
            "Use relevant context within this conversation's permissions. Quote someone "
            "when asked what was said, never to score a point."
        )


@dataclass(frozen=True)
class ClockLine:
    """State local time using the clock tool's formatter so the volatile message and a mid-turn
    read agree.
    """

    stated: str
    revision: int | None = None
    read_at: str = "unavailable"

    def render(self) -> str:
        line = _put(self.stated, "system")
        if self.revision is not None:
            line += (f" Computer observation {_put(self.revision)}, "
                     f"machine state read at {_put(self.read_at)}.")
        return line + "\n"


# ---- why nothing is shown of what a message was asked about --------------------

ABOUT_MISSING: Mapping[AboutMissing, str] = {
    "unread": "it could not be read just now",
    "not_shown": "it is gone or cannot be shown in this room",
}


# ---- the Instagram summons' head ---------------------------------------------


def _utc_minute(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M")


@dataclass(frozen=True)
class SummonsHead:
    """Frame the summons outside the blocks. Supply UTC because the header labels the instant as
    UTC. Escape the attributed username.
    """

    now: datetime
    summoned_by: str
    summoned: str
    max_chars: int

    def render(self) -> str:
        return (
            "You were tagged in a comment under a public Instagram post. Whatever "
            "you send is posted once, as a public reply to that comment, where "
            f"strangers read it. A reply longer than {_figure(self.max_chars)} characters "
            "is not posted at all. Saying nothing is a complete answer. It is now "
            f"{_utc_minute(self.now)} UTC. {_put(self.summoned_by)} tagged "
            f"you {_put(self.summoned, 'system')}. Under each item of the post is "
            "what a reading of it before this turn found, or that it was not read."
        )


#: Every typed builder this module declares, by name. The architecture test holds
#: it equal to the classes the module defines, so a builder cannot exist outside
#: the table and a table row cannot outlive its builder.
FRAMING: Mapping[str, type] = {
    cls.__name__: cls for cls in (
        ProactiveHeader, ComputeHeader,
        RelayHeader, LostJobHeader,
        RequestBody, ComputeBody, LostJobBody, ContextHeader, ClockLine, SummonsHead,
    )
}
