"""Keep each room's evolving norms and their explanations as linked accounts because a dated
chronicle alone cannot describe how a room works.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from math import ceil
from typing import TYPE_CHECKING, Literal

from nora.domain.lineage import Lineage

if TYPE_CHECKING:  # `nora.domain.models` imports this module
    from nora.domain.models import TranscriptRow

__all__ = [
    "ACCOUNT_CHARS_OBSERVED_MAX",
    "ACCOUNT_OUTPUT_TOKENS",
    "BODY_MAX_CHARS",
    "CHARACTER_KINDS",
    "CHARACTER_OUTCOMES",
    "CULTURE_OUTCOMES",
    "MAX_CONSECUTIVE_REJECTIONS",
    "NORA_MIN_EVIDENCE_EPISODES",
    "OUTPUT_TOKENS_PER_CHAR",
    "REVISE_REFUSALS",
    "Citable",
    "Culture",
    "CultureKeyForm",
    "CultureProposal",
    "CultureRevision",
    "Episode",
    "Refusal",
    "RoomMessage",
    "character_key",
    "check_revision",
    "nora_character_key",
    "social_citation",
    "split_culture_key",
    "unit_culture_key",
]

#: Budget 1.15 tokens per output character for dense Cantonese prose. Model-emitted Unicode
#: escapes can exceed this allowance, so increase the completion budget if truncation holds the
#: fold.
OUTPUT_TOKENS_PER_CHAR = 1.15

#: Keep the refusal threshold above normal output because each refusal holds the watermark and
#: repeats the batch. The database ceiling guards against corruption.
BODY_MAX_CHARS = 20_000

#: Share session outcomes with metric help. An unchanged revision differs from an explicit keep,
#: and an unsettled session holds the watermark until abandonment.
CULTURE_OUTCOMES = frozenset({
    "written", "unchanged", "kept", "refused", "unsettled", "abandoned",
})

#: The entity kinds a Character session writes besides a room
#: (`nora.language.character`), the `kind` label of
#: `nora_character_session_total`.
CHARACTER_KINDS = frozenset({"person", "unit", "nora"})

#: That metric's `outcome` vocabulary: the room's own, which every session
#: shares (`nora.language.character_session.EntitySessions`).
CHARACTER_OUTCOMES = CULTURE_OUTCOMES

#: Bound retries per key and batch because each unsettled run holds the watermark.
MAX_CONSECUTIVE_REJECTIONS = 3

#: Size reservations for expected completions with headroom because truncation stalls the
#: watermark. The refusal cap would reserve tokens the transport rarely needs.
ACCOUNT_CHARS_OBSERVED_MAX = 1_876

#: Estimated tokens for a Culture account, rounded up with room for the JSON envelope.
ACCOUNT_OUTPUT_TOKENS = ceil(
    ACCOUNT_CHARS_OBSERVED_MAX * OUTPUT_TOKENS_PER_CHAR) + 64


@dataclass(frozen=True, slots=True)
class Culture:
    """Key by the scheduler's conversation primary id because a thread key silently misses the
    watermark. Following the head's parents preserves the order of changes.
    """

    key: str
    head_revision_id: str
    updated_at: int


@dataclass(frozen=True, slots=True)
class CultureRevision:
    """One account linked to its parent. Dreamer writes always identify the model and
    instruction hash, though other writers may lack both.
    """

    id: str
    culture_key: str
    body: str
    written_at: int
    established_by: str
    parent_revision_id: str | None = None
    instruction_sha256: str | None = None
    model: str | None = None
    # The store derives disclosure scope and exclusions from citations. Equality compares
    # content only, and missing lineage restricts disclosure.
    lineage: Lineage = field(default=Lineage(), compare=False)
    exclude_persons: tuple[str, ...] = field(default=(), compare=False)
    #: Message and social citations record evidence separately from account equality.
    citations: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True, slots=True)
class CultureProposal:
    """Accept only prose because the store owns identity, parentage and time, and the runtime
    knows the model.
    """

    body: str
    #: The citations `check_revision` accepted, in the model's order.
    citations: tuple[str, ...] = ()


#: Refusals explain how to repair a revision. Nora's own sends alone cannot substantiate her
#: account, and revisions must pass disclosure checks.
REVISE_REFUSALS = frozenset({
    "unknown_entity", "empty", "too_long", "uncited", "unresolved_citation",
    "echo", "thin_evidence", "identifier", "coordinate", "ids_in_body",
})

#: A send id uniquely identifies a response episode within the unit and matches what the session
#: saw.
_EPISODE = re.compile(r"response:(\d+)")

#: Use network and item id because social items and Record messages have separate id spaces.
_SOCIAL = re.compile(r"social:([a-z]+):(\S+)")


def social_citation(network: str, item_id: str) -> str:
    """The citation a session writes for one social item: `social:` and the
    item's natural key, `network:item_id` (a network name holds no `:`)."""
    return f"social:{network}:{item_id}"

#: The outcomes that are evidence on their own, whatever the counts say
#: (`Episode.is_evidence`).
EPISODE_EVIDENCE_OUTCOMES = frozenset({"responded", "silent"})


#: One reaction can be anecdotal. Cap the evidence floor at the distinct episodes actually
#: shown.
NORA_MIN_EVIDENCE_EPISODES = 3


@dataclass(frozen=True, slots=True)
class Refusal:
    """One refused write: the `reason` (a `REVISE_REFUSALS` member) and a
    `detail` the model can act on."""

    reason: str
    detail: str


@dataclass(frozen=True, slots=True)
class Citable:
    """Only material shown to this session is citable. A self-revision must draw on evidence
    beyond Nora's words and meet the distinct episode floor.
    """

    messages: frozenset[int] = frozenset()
    nora: frozenset[int] = frozenset()
    episodes: frozenset[int] = frozenset()
    social: frozenset[str] = frozenset()
    echo_rule: bool = False
    min_episodes: int = 0
    #: Messages that told her directly how to act (Lessons L4). A write citing one is exempt from
    #: `min_episodes`: a correction is enough on its own, which is the point of the fast path.
    corrections: frozenset[int] = frozenset()


def check_revision(
    *, body: str, citations: tuple[str, ...], citable: Citable,
) -> Refusal | None:
    """Return None to allow staging. Require evidence the session actually received because an
    unread citation cannot substantiate a claim.
    """
    if not body.strip():
        return Refusal("empty", "the body is empty; write the account, or close "
                       "this entity as unchanged")
    shown = citable.messages
    numbers = re.findall(r"(?<![\d.])\d{3,}(?![\d.])", body)
    # An item id may be composite (a story frame's `<digits>_<digits>`): each
    # numeric part counts on its own.
    shown_items = {
        part for key in citable.social
        for part in re.findall(r"\d{3,}", key.partition(":")[2])
    }
    if any(int(n) in shown or n in shown_items for n in numbers):
        return Refusal("ids_in_body", "the account's text carries message or item numbers; put "
                       "them in `citations` only, and write the account as a description")
    if len(body) > BODY_MAX_CHARS:
        return Refusal("too_long", f"the body is {len(body)} characters, past the "
                       f"{BODY_MAX_CHARS} cap; write it shorter")
    if not citations:
        return Refusal("uncited", "cite at least one message id (`n` of a message "
                       "you were shown), or the `cite` of a social item you were "
                       "shown, that the account rests on")
    messages: set[int] = set()
    episodes: set[int] = set()
    items: set[str] = set()
    for raw in citations:
        text = str(raw).strip()
        episode = _EPISODE.fullmatch(text)
        social = _SOCIAL.fullmatch(text)
        if episode is not None and int(episode.group(1)) in citable.episodes:
            episodes.add(int(episode.group(1)))
        elif text.isdigit() and int(text) in citable.messages:
            messages.add(int(text))
        elif social is not None and f"{social.group(1)}:{social.group(2)}" in citable.social:
            items.add(f"{social.group(1)}:{social.group(2)}")
        else:
            return Refusal("unresolved_citation", f"{text!r} is not something you "
                           "can cite; cite only the `n` of a message you were "
                           "shown, the `cite` of a social item you were shown, "
                           "or the `response:<n>` of a shown episode "
                           "someone responded to (outcome `responded` or `silent`)")
    if citable.echo_rule and not episodes and not items and messages <= citable.nora:
        return Refusal("echo", "every citation is one of your own sends; your "
                       "account must rest on how people responded: cite the "
                       "`response:<n>` of an episode whose outcome is `responded` "
                       "or `silent`, or a message someone else wrote")
    if len(episodes) < citable.min_episodes and not (messages & citable.corrections):
        return Refusal("thin_evidence", f"cite at least {citable.min_episodes} "
                       f"different `response:<n>` episodes someone responded to "
                       f"(outcome `responded` or `silent`); you cited "
                       f"{len(episodes)}")
    return None


_CHARACTER_MARK = "#character:"


def character_key(unit: str, person_id: str) -> str:
    """The stored Culture account key for a person in one unit."""
    return f"{unit}{_CHARACTER_MARK}{person_id}"


def unit_culture_key(unit: str) -> str:
    """One account per unit across its rooms. The reserved suffix distinguishes it from room and
    person keys.
    """
    return f"{unit}#unit"


def nora_character_key(unit: str) -> str:
    """The `culture` key of Nora's own account in `unit`: what she is like HERE, as its people have
    met her. Per unit, never per room. No room, person or unit key ends in `#nora`."""
    return f"{unit}#nora"


#: What a `culture` key names, read back by `split_culture_key`.
CultureKeyForm = Literal["room", "unit", "nora", "character"]


def split_culture_key(key: str) -> tuple[CultureKeyForm, str, str | None]:
    """Decode form, owner and optional person. A character key alone cannot distinguish a room
    owner from a unit owner.
    """
    if _CHARACTER_MARK in key:
        owner, _, person = key.partition(_CHARACTER_MARK)
        return "character", owner, person
    if key.endswith("#unit"):
        return "unit", key.removesuffix("#unit"), None
    if key.endswith("#nora"):
        return "nora", key.removesuffix("#nora"), None
    return "room", key, None


@dataclass(frozen=True, slots=True)
class Episode:
    """A settled response episode for character reasoning. Open or unknown outcomes cannot
    support a revision.
    """

    send_id: int
    room: str
    text: str
    outcome: str
    reactions: int
    edits: int
    replies: tuple[TranscriptRow, ...] = ()
    #: Unquoted `follow` responses. Not shown to the session yet, so an
    #: episode with only these is not evidence (`is_evidence`).
    follows: int = 0
    turn_id: int | None = None

    @property
    def turn_handle(self) -> str | None:
        return f"t{self.turn_id}" if self.turn_id is not None else None

    @property
    def is_evidence(self) -> bool:
        """Count observable feedback only. A follow-up hidden from the session cannot
        substantiate a claim about the response.
        """
        if self.follows and not (self.replies or self.reactions or self.edits):
            return False
        return (
            self.outcome in EPISODE_EVIDENCE_OUTCOMES
            or bool(self.replies or self.reactions or self.edits)
        )


@dataclass(frozen=True, slots=True)
class RoomMessage:
    """One person's message as their session reads it: the Record row and the
    room it was said in (the room's `primary_id`, its culture key)."""

    room: str
    row: TranscriptRow
