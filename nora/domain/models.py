"""Platform-neutral data contracts. Every downstream module speaks these."""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Literal

from .asked_about import AboutReference, AskedAbout
from .computer_context import ComputerView
from .decision_log import DecisionRow
from .documents_context import DocumentsView
from .external_files import ExternalFileRef
from .lineage import RenderRoom
from .media import MediaBlob, MediaRef
from .self_presence import Presence
from .shared_state import SharedView
from .subagents_context import SubagentsView


@dataclass(frozen=True)
class ConversationTarget:
    """Where a reply goes. Hashable so it can key per-conversation locks and debounce."""

    platform: str
    conversation_id: str
    conversation_type: str
    # False selects text delivery because voice and text can share a room id.
    voice: bool = False
    # Keep conversation_id on the parent so the room transcript includes threaded messages. An
    # empty thread id routes replies to the parent.
    thread: str = ""
    # The voice room what it answers was heard in. A spoken reply is said there or not at all.
    voice_room: str = ""


@dataclass(frozen=True)
class Quote:
    """Point to the original message because quoting platforms may supply no reliable author
    name.
    """

    author_id: str
    # The quoting sender's unverified copy; never rendered to the model.
    text: str
    quoted_ts: int
    # Set only by code: a portal message's line by its row id, and the part of it that line says.
    row_id: int | None = None
    part: str | None = None


@dataclass(frozen=True)
class EditTarget:
    """Use either a platform handle or Signal's author and original timestamp. False
    mentions_known preserves existing mentions because some edits omit that information.
    """

    message_id: str = ""
    sent_ts: int | None = None
    mentions_known: bool = True


#: What a `Touch` does to the message it names. Closed on purpose: every
#: parser produces one of these two, and ingest records each in its own table
#: (`message_reaction`, `message_delete`).
TouchKind = Literal["reaction", "delete"]


@dataclass(frozen=True)
class Touch:
    """Reactions and withdrawals change existing messages. Recording them as speech would
    fabricate turns.
    """

    kind: TouchKind
    target: EditTarget
    # Used only to prefer that author when two rows share a Signal timestamp.
    target_author: str = ""
    emoji: str = ""
    # A take-back is its own appended row, never a delete of the earlier one.
    removed: bool = False


#: Signal places an invisible marker here and carries the mentioned identity separately.
MENTION_PLACEHOLDER = "\ufffc"


def strip_mention_placeholders(text: str) -> str:
    """`text` without its mention placeholders and the whitespace they leave
    at either end: what a message SAYS, for a place that quotes it back
    (a computer session's objective)."""
    return text.replace(MENTION_PLACEHOLDER, "").strip()


@dataclass(frozen=True)
class NormalizedMessage:
    platform: str                  # "signal"
    conversation_id: str           # base64 group id for Signal — platform-neutral key
    conversation_type: str         # "group" | "dm"
    sender_id: str                 # platform sender id (E.164 for Signal)
    sender_name: str | None        # platform-provided display name
    timestamp: int                 # ms epoch, platform-provided
    body: str                      # text + attachment placeholders
    raw: dict[str, Any]            # full envelope, persisted as raw_json
    # Use structured ids because the message body may contain only invisible mention markers.
    mentions: frozenset[str] = frozenset()
    # Keep the quote separately because Signal omits reply context from the body.
    quote: Quote | None = None
    # What the PLATFORM said about each attachment, in body order. Structural,
    # like `mentions`: the body carries `[image]`, and which attachment that
    # placeholder stands for lives here. Produced by the parser.
    media: tuple[MediaRef, ...] = ()
    # Keep platform handles alongside timestamps because Discord needs a handle and Signal has
    # none.
    message_id: str = ""
    # What Nora actually HOLDS for each attachment she managed to copy —
    # produced by `nora.ingest.stages.media`, never by the parser, and empty on
    # every message that carried none or whose bytes could not be fetched.
    #
    media_blobs: tuple[MediaBlob, ...] = ()
    # Persist recognized links with the message so handle resolution cannot see a partially
    # recorded row.
    external_files: tuple[ExternalFileRef, ...] = ()
    # Default to False for typed messages. Voice ingress sets this to route the reply back to
    # speech.
    voice: bool = False
    # The voice room it was heard in, by the platform's own word.
    voice_room: str = ""
    # An edit carries the new version and is recorded beside its target. Empty sender_id means
    # the platform omitted the editor. None marks an ordinary message.
    edit_of: EditTarget | None = None
    # Reactions and withdrawals have empty bodies because they update a target without adding
    # speech.
    touch: Touch | None = None
    # The platform channel id of the THREAD this was said in, or `""`. The
    # room is still `conversation_id` (the parent channel); the tag lets a
    # reply land back inside the same thread. See `ConversationTarget.thread`.
    thread: str = ""
    # None before admission, empty when admission found no enclosing unit.
    admitted_unit: str | None = field(default=None, compare=False, repr=False)
    # Set only by the portal's intake: what the message was asked about, resolved as the turn runs.
    about: AboutReference | None = None
    # The platform's own structured "everyone" tag, set by the parser and never read from the
    # body. It names nobody, so it stays out of `mentions`.
    tags_everyone: bool = False
    # The platform marks the account as a bot's. It is recorded like any message and wakes nobody.
    by_bot: bool = False
    # Said by a parser alone, and only where it knows that the sender typed the body as plain text.
    typed_words: bool = False

    def addressed_by_tag(self, self_ids: Collection[str]) -> Literal["mention", "everyone"] | None:
        """The one rule for whether the message's own tags address Nora: her id among the
        mentions, else the platform's tag-everyone. Every reader of "addressed" calls this."""
        if any(m in self_ids for m in self.mentions):
            return "mention"
        return "everyone" if self.tags_everyone else None

    def target(self) -> ConversationTarget:
        return ConversationTarget(
            self.platform, self.conversation_id, self.conversation_type,
            voice=self.voice, thread=self.thread, voice_room=self.voice_room,
        )


@dataclass(frozen=True)
class PersonRef:
    person_id: str
    name: str
    first_name: str = ""
    last_name: str = ""
    # Room names and handles help Nora tell who a message is about. Sender
    # identity always comes from platform IDs because display names are spoofable.
    aliases: tuple[str, ...] = ()

    def with_aliases(self, names: Iterable[str]) -> PersonRef:
        return replace(self, aliases=tuple(dict.fromkeys((*self.aliases, *names))))


class DeliveryStatus(Enum):
    """Persist the delivery state by value and reject unrecognized states on read."""

    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    # The send may have landed and its answer is lost — terminal (a pending
    # row would keep the owner valid and invite a blind resend), never
    # folded into `failed`: an unknown outcome is not a proven non-send.
    UNCERTAIN = "uncertain"
    # Never handed to the platform: a person stopped what it was for. No failure.
    WITHHELD = "withheld"


@dataclass(frozen=True)
class TranscriptRow:
    """One row as returned by `RecordStore.recent`;
    `nora.infra.sql.record_store.SqlRecordStore` produces this shape at runtime.
    """

    id: int
    sender_id: str
    sender_name: str | None
    ts: int
    body: str | None
    is_nora: bool
    delivery_status: DeliveryStatus
    raw_json: str | None
    # None means no reply. Resolve authors from the original row because quoted metadata can be
    # unreliable.
    quoted_ts: int | None = None
    # The raw `messages.media_json` text — a JSON array of the `MediaBlob`s
    # Nora holds for this row, or None when she holds none. Returned as stored,
    # not as objects. Media readers decode it through `nora.domain.media`.
    media_json: str | None = None
    # Use stored links for resolution only because renderers replace URLs in the body itself.
    external_files_json: str | None = None
    # Keep the operator's person_name separate because senders can spoof sender_name. None means
    # the assembler could not identify a person.
    person_name: str | None = None
    # None means the sender was unresolved at ingest. Cross-store joins use the resolved person.
    person_id: str | None = None
    # Show the latest body but retain the original id, timestamp and envelope to preserve
    # chronology.
    edit: RowEdit | None = None
    # None means the read did not supply a reaction count.
    reactions: RowReactions | None = None
    turn_id: int | None = None
    mention_persons: tuple[str, ...] = ()
    unit: str | None = None
    # What an earlier portal line was asked about, by its kind and its name where one may be told.
    about: str | None = None

    @property
    def turn_handle(self) -> str | None:
        return f"t{self.turn_id}" if self.is_nora and self.turn_id is not None else None


@dataclass(frozen=True)
class RowEdit:
    """Use the latest edit envelope with its body because mention offsets refer to that version."""

    ts: int
    was: str | None
    raw_json: str | None = None


@dataclass(frozen=True)
class ReactionRow:
    """One reaction event. The platform actor ID identifies an account, and
    the row ID breaks ties between events with the same timestamp.
    """

    id: int
    message_id: int
    sender_id: str
    emoji: str
    removed: bool
    ts: int
    created_at: Any = None


#: Render only the custom emoji name because its wire id is a private platform identifier.
_CUSTOM_EMOJI = re.compile(r"<a?:([A-Za-z0-9_]+):[0-9]+>")

#: Replace oversized strings whole because cutting a glyph can change its meaning.
_EMOJI_DISPLAY_MAX = 24

#: The most standing (emoji, n) pairs a tool result lists per message; the
#: rest reads as `reactions_more`.
REACTION_PAIRS_MAX = 16

#: The label's character ceiling on a surface that does not budget the
#: annotation itself (the tag transcript); a budgeted render passes its own
#: cap to `RowReactions.bounded_label`.
REACTION_LABEL_MAX = 240


def emoji_display(emoji: str) -> str:
    """Strip platform ids from custom emoji and bound unrecognized text without cutting glyphs."""
    custom = _CUSTOM_EMOJI.fullmatch(emoji)
    if custom is not None:
        return f":{custom.group(1)[:32]}:"
    if len(emoji) <= _EMOJI_DISPLAY_MAX and "<" not in emoji and ">" not in emoji:
        return emoji
    return "[emoji]"


def display_reactions(counts: Iterable[tuple[str, int]]) -> dict[str, int]:
    """Merge counts after projection because distinct wire emoji can share one visible handle."""
    out: dict[str, int] = {}
    for emoji, n in counts:
        shown = emoji_display(emoji)
        out[shown] = out.get(shown, 0) + n
    return out


@dataclass(frozen=True)
class RowReactions:
    """Fold each actor's latest transition. With complete coverage, empty counts after recorded
    activity mean all withdrew. Partial or unordered evidence withholds counts because it cannot
    establish state.
    """

    counts: tuple[tuple[str, int], ...] = ()
    observed_at: int | None = None
    recorded: int = 0
    coverage: str = "recorded"

    @property
    def display_counts(self) -> tuple[tuple[str, int], ...]:
        """`counts` as model-facing pairs (`display_reactions`)."""
        return tuple(display_reactions(self.counts).items())

    def bounded_label(self, cap: int) -> str | None:
        """Fit whole escaped pairs within the cap and count omissions because slicing can split
        an emoji. Preserve coverage warnings.
        """
        if self.coverage != "recorded":
            return self.coverage
        out: list[str] = []
        used = dropped = 0
        for shown, n in self.display_counts:
            pair = f"{shown}x{n}"
            cost = len(pair) + bool(out)
            if used + cost <= cap:
                out.append(pair)
                used += cost
            else:
                dropped += n
        if dropped:
            marker = f"+{dropped}"
            return " ".join([*out, marker]) if out else marker
        return " ".join(out) or ("removed" if self.recorded else None)

    @property
    def label(self) -> str | None:
        """The annotation text — `bounded_label` at `REACTION_LABEL_MAX`, the
        ceiling a surface without its own budget takes."""
        return self.bounded_label(REACTION_LABEL_MAX)


def fold_reactions(rows: Iterable[ReactionRow]) -> dict[int, RowReactions]:
    """Fold each message's newest event per actor and emoji into current counts."""
    latest: dict[tuple[int, str, str], ReactionRow] = {}
    recorded: dict[int, int] = {}
    observed: dict[int, int] = {}
    for r in rows:
        recorded[r.message_id] = recorded.get(r.message_id, 0) + 1
        observed[r.message_id] = max(observed.get(r.message_id, 0), r.ts)
        key = (r.message_id, r.sender_id, r.emoji)
        prev = latest.get(key)
        if prev is None or r.id > prev.id:
            latest[key] = r
    return states_from_standing(
        ((r.message_id, r.emoji, r.removed) for r in latest.values()),
        recorded=recorded,
        observed=observed,
    )


def states_from_standing(
    standing: Iterable[tuple[int, str, bool]],
    *,
    recorded: Mapping[int, int],
    observed: Mapping[int, int],
    partial: Collection[int] = (),
) -> dict[int, RowReactions]:
    """Count only latest standing reactions using the same fold across stores. Retain partial
    evidence without inferring complete counts.
    """
    withheld = frozenset(partial)
    standing_counts: dict[int, dict[str, int]] = {}
    for message_id, emoji, removed in standing:
        if removed or message_id in withheld:
            continue
        per = standing_counts.setdefault(message_id, {})
        per[emoji] = per.get(emoji, 0) + 1
    return {
        message_id: RowReactions(
            counts=(
                () if message_id in withheld
                else tuple(sorted(standing_counts.get(message_id, {}).items()))
            ),
            observed_at=observed[message_id],
            recorded=recorded[message_id],
            coverage="partial" if message_id in withheld else "recorded",
        )
        for message_id in recorded
    }


@dataclass(frozen=True)
class EditedMessage:
    """Compare current body and mentions together. None means unknown mentions. Reuse original
    media, reply target and handle because edits can omit them. An empty handle means none was
    supplied.
    """

    id: int
    ts: int
    sender_id: str
    person_id: str | None
    is_nora: bool
    body: str | None
    mentions: frozenset[str] | None
    first_body: str | None
    platform_message_id: str = ""
    replies_to_nora: bool = False
    edited_ts: int | None = None
    # Signal timestamps identify redeliveries. Check staleness against the maximum because the
    # last arrival may come from a slower clock.
    edit_timestamps: frozenset[int] = frozenset()
    # The `messages.media_json` of the original: the handles an edit's
    # attachment placeholders are given back, instead of re-fetching bytes
    # Nora already holds (`nora.ingest.stages.edit_media`).
    media_json: str | None = None
    # `messages.hidden_at IS NOT NULL`: hidden (a platform delete or unsend). The
    # row is still on record, so a lookup still finds it; a stage that would attach
    # or fold something onto it must not (`nora.ingest.stages.edit_target`).
    hidden: bool = False
    # Whether this version tagged everyone. None: unknown, a version stored before the flag was
    # kept or an edit that could not carry tags, as with `mentions`.
    tags_everyone: bool | None = None


def mentions_json(mentions: frozenset[str]) -> str:
    """Serialize sorted mention ids consistently for messages and edits across independent
    stores. An empty set is "[]", never NULL: NULL means stored before the column existed.
    """
    return json.dumps(sorted(mentions))


def parse_mentions_json(text: str | None) -> frozenset[str] | None:
    """The inverse, total: NULL or anything that is not a JSON list of
    strings is None («unknown»), never an empty set («mentioned nobody»)."""
    if text is None:
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return frozenset(value)


#: The key under which a stored raw envelope keeps `NormalizedMessage.tags_everyone`.
TAGS_EVERYONE_KEY = "tags_everyone"


#: A NUL as JSON writes it, which Postgres reads in no JSON; a backslash before it is a word's.
_NUL = re.compile(r"(?<!\\)((?:\\\\)*)\\u0000")


def recorded_raw_json(message: NormalizedMessage) -> str:
    """The raw envelope as stored, with the typed tag-everyone flag beside it so a later read
    (an edit's earlier version, a window) can recover what the parser concluded."""
    text = json.dumps({**message.raw, TAGS_EVERYONE_KEY: message.tags_everyone})
    return _NUL.sub(r"\1", text)


def recorded_edit_raw_json(message: NormalizedMessage) -> str:
    """As `recorded_raw_json`, but an edit that could not carry tags (`EditTarget.mentions_known`)
    stores no flag, so a later comparison reads «unknown», not «false»."""
    if message.edit_of is not None and not message.edit_of.mentions_known:
        return json.dumps({k: v for k, v in message.raw.items() if k != TAGS_EVERYONE_KEY})
    return recorded_raw_json(message)


def parse_tags_everyone(raw_json: str | None) -> bool | None:
    """The stored flag, total: None («unknown») for NULL, unreadable JSON or a row stored
    without the key, never False."""
    if raw_json is None:
        return None
    try:
        value = json.loads(raw_json).get(TAGS_EVERYONE_KEY)
    except (TypeError, ValueError, AttributeError):
        return None
    return value if isinstance(value, bool) else None


@dataclass(frozen=True)
class UnattributedRow:
    """Keep platform because sender ids are platform-specific and retain the envelope to link a
    Signal phone number and UUID to one account. An attachment-only message has body=None.
    """

    id: int
    platform: str
    sender_id: str
    ts: int
    body: str | None
    # The conversation the message was in. Like `platform`, it is carried
    # because `TranscriptRow` (already conversation-scoped) omits it. REQUIRED,
    # not defaulted: an omission is a construction error, not a blank room.
    conversation_id: str
    raw_json: str | None = None
    # The custody index for this row, exactly as `TranscriptRow` carries it:
    # what a photo showed lives behind a join keyed on this column, not in
    # `body`. Defaulted, so every existing construction stays valid.
    media_json: str | None = None
    unit: str | None = None


@dataclass(frozen=True)
class TagContext:
    """Everything the tagging path assembles before the model is constructed."""

    tag_id: str                    # uuid4 hex — the correlation id
    message: NormalizedMessage
    tagger: PersonRef | None       # None = unmapped sender
    transcript: tuple[TranscriptRow, ...]   # oldest-first rows from db.recent
    started_at: float              # perf_counter, for the latency histogram
    # The trace schema still records the size of the retired note index.
    # Interleave typed events by their own timestamps. Never render them as a speaker's words.
    source_events: tuple[Any, ...] = ()
    # Mark failed reads explicitly because an empty result would imply no observations exist.
    source_reads_failed: bool = False
    source_events_more: int = 0
    # Read retained objects afresh beyond the recency window because notes store pointers only.
    retained_sources: tuple[Any, ...] = ()
    retained_sources_more: int = 0
    # Include decisions across the unit because a related action can originate in another room.
    decisions: tuple[tuple[str, tuple[DecisionRow, ...]], ...] = ()
    # Leave wildcard rooms empty because an address book cannot establish live membership.
    room_members: tuple[PersonRef, ...] = ()
    # Refresh each turn because a cached live transport can lead to a promised send that fails.
    # None selects network-only presence. Never identify other groups.
    presence: Presence | None = None
    # Check each section against the destination room. None means no policy context is
    # available.
    lineage_room: RenderRoom | None = None
    # None means no reader. Unavailable means a failed read and cannot establish an empty unit.
    shared: SharedView | None = None
    # None hides this block when disabled, unwired or inactive without an open or lapsed task.
    computer: ComputerView | None = None
    # None suppresses the document block when disabled, unwired or empty.
    documents: DocumentsView | None = None
    # None suppresses the worker block when disabled, unwired or without recent jobs.
    subagents: SubagentsView | None = None
    # The deeper quote-read rows when the prompt shows fewer. Empty means use
    # `transcript`.
    lookup_transcript: tuple[TranscriptRow, ...] = ()
    # The line a portal message answers, read by its row id as the turn runs; None when it is
    # gone or could not be read. Beside the transcript, never in it.
    quoted: TranscriptRow | None = None
    # What a portal message was asked about, read as the turn runs, or why nothing of it is shown.
    asked_about: AskedAbout | None = None
    # What the graph is searched for, where that is more than the message.
    words: str = ""


