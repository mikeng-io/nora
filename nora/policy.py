"""`policy.toml` → the grant predicate.

WHAT IS ALLOWED. Separate from `config.toml` (deploy cadence) and
`identity.toml` (changes when a human joins) because policy changes when TRUST
changes — the same argument DEC-8 used to split config from identity. An
allowlist buried among port numbers is an allowlist nobody reviews.

Everything here names people by `person_id`, never by a phone number or a
platform id. Adding an account to `identity.toml` therefore grants it access
everywhere that person is already allowed — one edit, not one per room — and
this file stays readable without knowing anyone's phone number. Note the
consequence: allowlisting `miles` grants EVERY account he holds.

Deny by default, and an empty allowlist REFUSES TO START. Under R-5 Nora is
silent when broken, so a silently-denied Nora is indistinguishable from a
working one; a loud startup error is the only honest failure here. This
codebase's own `.env` states the principle: "You get a loud error instead of a
silent mute."
"""

from __future__ import annotations

import logging
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from nora.domain.ports import ChannelDirectory
from nora.domain.resource_registry import (
    DEFAULT_WORKSPACE as DEFAULT_WORKSPACE,
)
from nora.domain.resource_registry import (
    Conversation as Conversation,
)
from nora.domain.resource_registry import (
    DiscoveredRooms,
    PolicyRegistry,
)
from nora.domain.resource_registry import (
    fold_room_name as _fold,
)
from nora.domain.self_presence import PLATFORM_NAMES

# Not a person_id: the wildcard admitting anyone in a conversation.
EVERYONE = "*"

log = logging.getLogger("nora.policy")

#: A Nora workspace name may be used verbatim as a Honcho workspace id (when
#: `identity.toml` binds it to nothing), and Honcho refuses any resource id
#: outside this alphabet with a 422 — at feed time, silently, off the reply
#: path. Refused here, at startup, instead.
_WORKSPACE_NAME = re.compile(r"^[a-zA-Z0-9_-]+$")


#: A Discord snowflake is a 64-bit id — 17-20 decimal digits in practice. The
#: length bound is a sanity check on a hand-copied value, not a parser.
_SNOWFLAKE_DIGITS = range(17, 21)


def _is_snowflake(value: str) -> bool:
    """Whether `value` can name a Discord channel.

    ASCII decimal digits only, and NOT `str.isdigit()`, which is fail-open in
    both directions: it accepts superscripts (`"²"`), which `int()` then refuses, so a line
    that can NEVER route passed startup and failed at send time
    indistinguishably from a deleted channel; and it accepts Arabic-Indic
    digits, which `int()` DOES parse, so such an id silently routed while
    reading as something else. `nora.platform.discord.music_notify.
    is_snowflake` is the same predicate at the other end of the wire — two
    copies because `nora.policy` and `nora.platform` may not import each
    other, pinned by a test that asserts they agree."""
    return (
        value.isascii()
        and value.isdecimal()
        and len(value) in _SNOWFLAKE_DIGITS
    )


class PolicyError(Exception):
    """A policy problem that must stop the process at startup."""


@dataclass(frozen=True)
class Policy:
    """The resolved allowlists. `is_allowed` is the whole public surface."""

    conversations: tuple[Conversation, ...]
    dm_persons: frozenset[str] = frozenset()
    _by_id: dict[tuple[str, str], Conversation] = field(repr=False, default_factory=dict)
    _voice_by_guild: dict[tuple[str, str], Conversation] = field(
        repr=False, default_factory=dict,
    )
    _music_by_guild: dict[tuple[str, str], Conversation] = field(
        repr=False, default_factory=dict,
    )
    # unit -> the Nora WORKSPACE it belongs to (the hierarchy workspace > unit
    # > room). Filled only from a `[units]` table; empty
    # when the file has none, and then `units_declared` is False and every
    # unit belongs to `DEFAULT_WORKSPACE`.
    _unit_workspace: dict[str, str] = field(repr=False, default_factory=dict)
    units_declared: bool = False
    # `(platform, guild_id)` -> the whole-server `[[conversations]]` entry that
    # covers it (a `Conversation` with `guild` set, never a room).
    _by_guild: dict[tuple[str, str], Conversation] = field(
        repr=False, compare=False, default_factory=dict,
    )
    _channels: ChannelDirectory | None = field(repr=False, compare=False, default=None)
    _discovery: DiscoveredRooms | None = field(repr=False, compare=False, default=None)
    _primary: str | None = field(repr=False, compare=False, default=None)
    registry: PolicyRegistry = field(repr=False, compare=False, init=False)

    def __post_init__(self) -> None:
        registry = PolicyRegistry(
            self.conversations, units=self._unit_workspace, units_declared=self.units_declared,
            declared_ids=self._by_id, spaces=self._by_guild,
            voice_rooms=self._voice_by_guild, music_rooms=self._music_by_guild,
            channels=self._channels, discovery=self._discovery, primary=self._primary,
        )
        object.__setattr__(self, "registry", registry)

    def conversation(self, platform: str, conversation_id: str) -> Conversation | None:
        return self.registry.conversation(platform, conversation_id)

    def rooms(self) -> tuple[Conversation, ...]:
        return self.registry.rooms()

    def shows_self_in(self, platform: str, conversation_id: str) -> bool:
        """Whether her unit-wide account (`<self>`) may render in this room
        (R-31). The account is written from her sends in
        every room of the unit, including rooms with `location` on, where she
        may have answered where someone is. So a room renders it only if it
        has `location = true` itself (its audience already holds that trust),
        or no room of its unit has (then no send came from a location room). A
        location-off room of a mixed unit does not: no block, not an empty one.
        An unknown room does not."""
        convo = self.conversation(platform, conversation_id)
        if convo is None or not convo.unit:
            return False
        return convo.location or True not in self.registry.location_flags(convo.unit)

    def shows_self_to_unit(self, unit: str) -> bool:
        """Whether `<self>` may render in a unit-scoped prompt (a Cognition
        session, whose agenda may span rooms and whose sends can reach any
        room of the unit): only when every room of the unit agrees on
        `location`, so the account is never shown where a location-off room
        could be the audience."""
        return len(self.registry.location_flags(unit)) == 1

    def workspace_of(self, unit: str) -> str | None:
        """The Nora workspace `unit` belongs to, or `None` when the file
        declares `[units]` and this unit is not in it.

        With no `[units]` table every unit — named in this file or not —
        belongs to `DEFAULT_WORKSPACE`: that is the back-compat reading of a
        policy written before workspaces existed, and `load_policy` refuses a
        `[units]` table that leaves any room's unit out, so `None` is only
        ever the answer for a unit no room here has."""
        return self.registry.workspace_of(unit)

    def unit_workspaces(self) -> Mapping[str, str]:
        """The workspace of each unit used by the file's rooms or spaces."""
        return self.registry.unit_workspaces()

    def voice_room(self, platform: str, guild_id: str) -> Conversation | None:
        """The room a spoken utterance from `guild_id` belongs to, or `None`.

        `None` is a REFUSAL, not a fallback: a guild with no room marked
        `voice = true` has no place to put speech, and the wake path answers
        400 rather than inventing one. Deny-by-default, exactly as the room
        gate is — and the reason the guild id is the thing checked at all
        (see `Conversation.voice`).

        The resolution is explicit rather than inferred from "the only room in
        that guild". Today every guild happens to hold exactly one allowlisted
        room, so inference would work and would keep working right up until it
        silently picked the wrong one."""
        return self.registry.voice_room(platform, guild_id)

    def music_channel_for(self, platform: str, guild_id: str) -> str | None:
        """The CHANNEL id `guild_id`'s music announcements are posted in, or
        `None`.

        Returns the id rather than the declaring `Conversation` — unlike
        `voice_room`, whose caller records INTO the room it gets back. Here
        the room is only where the operator wrote the answer down; the answer
        itself is a sibling channel that is not a room at all (see
        `Conversation.music_channel`), so handing back the declaring room
        would invite a caller to treat it as the destination.

        `None` is a FALLBACK rather than a refusal: a guild that has not opted
        in announces into the channel its session started in. Speech has no
        such fallback — there is no place to put an utterance other than the
        room the operator named — which is why `voice_room`'s `None` is a 400
        and this one is not.

        Explicit rather than inferred from "the only room in that guild", for
        `voice_room`'s reason: inference works right up until it silently
        picks the wrong one."""
        convo = self.registry.music_room(platform, guild_id)
        return convo.music_channel if convo is not None else None

    def home_rooms(self) -> dict[str, Conversation]:
        """Unit -> its home room, for every unit that named
        one. A unit with none is absent, never guessed: the proactive
        adaptor does not run there, and its tool source builds nothing
        room-scoped for it. `load_policy` has already refused two."""
        return self.registry.home_rooms()

    def proactive_allowed(self, *, platform: str, conversation_id: str) -> bool:
        """The fire-time screen for a `kind="proactive"` row: the ROOM
        must be listed AND flagged `proactive = true`. No person is checked,
        because the row's owner is Nora's `ai_peer` id and that id is, by
        construction, nobody in `identity.toml`. Deny by default, like
        `is_allowed`: an unlisted room and an unflagged room answer the same
        `False`."""
        convo = self.conversation(platform, conversation_id)
        return convo is not None and convo.proactive

    def is_allowed(self, *, platform: str, conversation_id: str, person_id: str | None) -> bool:
        """The grant predicate, in full.

        Both gates must pass: the ROOM must be listed, and the SENDER must be
        allowed within it.

        `persons = "*"` admits an UNMAPPED sender too. The room is the trust
        boundary the operator drew, and D6 already settled that an unmapped
        sender is answered but never remembered (no `person_id`, so nothing is
        fed to Honcho). Refusing them here would both reverse that and make
        `"*"` almost pointless — it would then admit only people who are
        already mapped, which is what an explicit list is for.

        An explicit list still excludes them: `None` is not in `persons`, so
        an unrecognised sender in a `persons = ["miles"]` room is refused.
        """
        convo = self.conversation(platform, conversation_id)
        if convo is None:
            return False                      # room not listed → deny
        if convo.persons is None:
            return True                       # "*" — anyone in this room
        return person_id in convo.persons


def permissive_policy() -> Policy:
    """A Policy that allows every conversation and every sender.

    OFFLINE AND EVAL HARNESSES ONLY. `nora.app.offline` builds pipelines for
    `tests/integration` and `evals/`, which drive synthetic conversation ids
    that no real `policy.toml` would list; without this every harness message
    would be refused by the room gate and every test would exercise nothing.

    Production must never reach this — deny-by-default is the entire point of
    the file — and `tests/test_boundaries.py` asserts `nora/app/composition.py`
    does not reference it.
    """
    return _PermissivePolicy(conversations=())


@dataclass(frozen=True)
class _PermissivePolicy(Policy):
    # The rooms `conversation()` has synthesized, so an enumerating consumer
    # (`rooms_of_unit` for the `standing` view's room loop) sees the rooms a
    # harness has actually driven — a real policy's rooms are declared; this
    # one's exist only once admitted. Frozen, so the registry lives in a
    # mutable member.
    _seen: dict = field(default_factory=dict)

    def conversation(self, platform: str, conversation_id: str) -> Conversation:
        key = (platform, conversation_id)
        if key in self._seen:
            return self._seen[key]
        convo = Conversation(
            platform=platform, ids=frozenset({conversation_id}), persons=None,
            primary_id=conversation_id,
            # Opted IN to the Relevance Gate:
            # the offline/eval harnesses this policy exists for must be able to
            # drive the gate — an untagged message reaching
            # `RelevanceGatePolicy` here marks `EngageDecision.relevance_gate`
            # exactly as an opted-in production room's would. Inert everywhere
            # else: the verdict only matters when a harness has ALSO wired a
            # `RelevanceGatePolicy` into its engage chain, which nothing does
            # by default.
            relevance_gate=True,
        )
        self._seen[key] = convo
        return convo

    def is_allowed(self, *, platform: str, conversation_id: str, person_id: str | None) -> bool:
        return True

    def voice_room(self, platform: str, guild_id: str) -> Conversation:
        """Any guild resolves, to a room named for that guild — the harnesses'
        reason again. A synthetic `"<guild>/voice"` rather than a real channel
        id: this policy invents rooms by construction, and a fabricated
        channel snowflake would read like one a deployment might actually
        have."""
        return self.conversation(platform, f"{guild_id}/voice")

    # NO `music_channel_for` override, deliberately: the inherited one answers
    # `None` for every guild, and `None` is music's FALLBACK (announce where
    # the session started), not its refusal. Inventing a channel here would
    # route a harness's announcements at an id nothing can send to —
    # `voice_room` overrides precisely because `None` there WOULD refuse.

    def rooms(self) -> tuple[Conversation, ...]:
        """The rooms admitted so far — the only ones a synthesized policy
        can honestly name."""
        return tuple(self._seen.values())

    def proactive_allowed(self, *, platform: str, conversation_id: str) -> bool:
        """Every room, for the harnesses' reason: the act suite drives
        proactive rows through a heartbeat over synthetic ids. `home_rooms`
        stays empty — allowing a row to FIRE anywhere is not the same as
        inventing a room to DECIDE in."""
        return True


class _ConversationEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    platform: str
    # `None` only on a `guild` entry, which names the whole server instead
    # (see `Conversation.guild`); every other entry still requires it.
    id: str | None = None
    # A WHOLE DISCORD SERVER, by its one guild id. Every room-channel of the
    # guild becomes a room of this entry's `unit` at runtime — the file never
    # names a channel id. `ignore`/`ambient` then name channels by NAME:
    # ignored channels are never admitted; ambient ones get the entry's own
    # `relevance_gate` opt-in regardless of it. Discord only; a snowflake.
    guild: str | None = None
    ignore: list[str] = Field(default_factory=list)
    ambient: list[str] = Field(default_factory=list)
    # Telegram CHANGES chat.id when a group is upgraded to a supergroup,
    # reporting the old id once via migrate_to_chat_id. Without this the
    # allowlist silently stops matching and Nora goes quiet — invisible under
    # R-5.
    also_ids: list[str] = Field(default_factory=list)
    label: str = ""
    persons: list[str] | str = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    # See `Conversation.location` (DEC-74/79): relaxes `where_is`'s disclosure
    # gate for this room. Default False — the disclosure guard stays strict.
    location: bool = False
    # See `Conversation.unit` (DEC-105): the social unit this room belongs
    # to. `send_to` may only relay BETWEEN rooms that share it.
    unit: str = "nora"
    # See `Conversation.relevance_gate`: opts
    # THIS room into the Relevance Gate's consideration of its untagged
    # traffic. Default False — the right to speak uncalled is granted per
    # room, never inherited from being answerable.
    relevance_gate: bool = False
    # See `Conversation.home_room`: the ONE
    # room of this unit the proactive adaptor stands in. Default False.
    home_room: bool = False
    # See `Conversation.proactive`: may a proactive row fire HERE.
    # Default False — unprompted speech is granted per room, never inherited.
    proactive: bool = False
    # See `Conversation.voice`: every voice channel in THIS room's guild speaks into this
    # room. Default False — a room takes no speech until the operator says so.
    voice: bool = False
    # See `Conversation.music_channel`: the SIBLING channel id this guild's music
    # announcements are posted in. Absent is the default — an unset guild keeps
    # announcing where its session started.
    music_channel: str | None = None
    # See `Conversation.description`: what kind of room this is, in the
    # operator's own words. Absent is the default — `extra = "forbid"` is in
    # force here, so this entry is what makes the key legal at all.
    description: str | None = None

    @field_validator("music_channel")
    @classmethod
    def _blank_music_channel_is_absent(cls, value: str | None) -> str | None:
        """`music_channel = ""` is the operator writing nothing, and it must
        arrive as `None`: two spellings of "no destination" is how one of them
        reaches `isdigit()` and refuses startup over a line that meant
        nothing. Same reason `description` normalises."""
        if value is None:
            return None
        return value.strip() or None

    @field_validator("description")
    @classmethod
    def _blank_description_is_absent(cls, value: str | None) -> str | None:
        """`description = ""` is the operator writing nothing, and it must
        arrive as `None` rather than as an empty string: the render asks
        «is there a description» and two spellings of "no" is how a block
        ends up printed with nothing in it."""
        if value is None:
            return None
        return value.strip() or None

    @field_validator("persons")
    @classmethod
    def _check_persons(cls, value: list[str] | str) -> list[str] | str:
        if isinstance(value, str) and value != EVERYONE:
            raise ValueError(
                f"persons must be a list of person_ids or the string "
                f'"{EVERYONE}"; got {value!r}'
            )
        return value


class _UnitEntry(BaseModel):
    """One `[units.<unit>]` table: which Nora workspace the unit belongs to.

    Only the STRUCTURE lives here. Which Honcho workspace a Nora workspace is
    bound to is an external binding and lives in `identity.toml`'s
    `[workspaces.<name>]` (`nora.persons_file`), for DEC-8's reason: this file
    changes when trust changes, and a Honcho id is not a trust answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    workspace: str
    primary: bool = Field(default=False, strict=True)

    @field_validator("workspace")
    @classmethod
    def _check_workspace(cls, value: str) -> str:
        if not _WORKSPACE_NAME.match(value):
            raise ValueError(
                f"workspace {value!r} must match ^[a-zA-Z0-9_-]+$ — a workspace "
                "with no binding in identity.toml is used verbatim as its "
                "Honcho workspace id, and Honcho refuses any other character"
            )
        return value


class _PolicyFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "deny"
    dm: dict[str, list[str]] = Field(default_factory=dict)
    conversations: list[_ConversationEntry] = Field(default_factory=list)
    # `None` — the table is ABSENT — is the back-compat case: every unit
    # belongs to `DEFAULT_WORKSPACE`. Present, it must be complete; see
    # `load_policy`.
    units: dict[str, _UnitEntry] | None = None

    @field_validator("default")
    @classmethod
    def _only_deny(cls, value: str) -> str:
        if value != "deny":
            raise ValueError(
                'default must be "deny" — an allow-by-default Nora would join '
                "any group she is added to, and there is no second gate behind "
                "this one"
            )
        return value


def load_policy(
    path: Path, *, channels: ChannelDirectory | None = None,
    discovery: DiscoveredRooms | None = None,
) -> Policy:
    path = Path(path).expanduser()
    if not path.exists():
        raise PolicyError(
            f"policy file not found: {path}. Nora refuses to start without one "
            "rather than running mute — see policy.example.toml, and "
            "`nora groups` for the conversation ids to put in it."
        )
    with path.open("rb") as f:
        try:
            data = tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise PolicyError(f"invalid TOML in {path}: {exc}") from exc
    try:
        parsed = _PolicyFile.model_validate(data)
    except ValidationError as exc:
        raise PolicyError(str(exc)) from exc

    conversations, by_id, by_guild = _conversation_entries(parsed.conversations)
    _check_space_units(conversations, by_guild)

    # EVERY ALLOWED ROOM CARRIES A LABEL. `UnitRoom.label`
    # (`nora.app.composition._unit_rooms`) renders `label` or a floor —
    # `UNNAMED_ROOM`, «a room with no name» — for a room left unlabelled, so a
    # missing label never puts a raw `primary_id` on the model's wire (R-18).
    # That floor is the right failure mode for OLD data a render meets after
    # the fact; it is the wrong one for a room the operator is choosing to ADD
    # to `policy.toml` — two unlabelled rooms then render identically,
    # silently, and the
    # operator who wrote neither label finds out from a confused reply
    # instead of from this file. Refused here, in `policy.toml`'s own
    # refuse-to-start shape (R-5), the same way a second home room already
    # is — never left to the render-time floor to paper over.
    for convo in conversations:
        if not convo.label:
            raise PolicyError(
                f"{convo.platform}:{convo.primary_id!r} has no label. Every "
                "allowed room needs one: it is what every model-facing "
                "render calls the room, and two unlabelled rooms would "
                "otherwise render as the same room. Add "
                f'label = "..." to this conversation in {path}.'
            )

    # ONE home room per unit. Two would make «which room does the
    # unit-keyed adaptor stand in» a guess, and a guessed room is a
    # disclosure decision nobody made — the exact thing `home_room` exists to
    # have the operator make. Refused at startup, in `policy.toml`'s own
    # refuse-to-start shape (R-5), never resolved by picking the first.
    homes: dict[str, Conversation] = {}
    for convo in conversations:
        if not convo.home_room:
            continue
        other = homes.get(convo.unit)
        if other is not None:
            raise PolicyError(
                f"unit {convo.unit!r} names two home rooms "
                f"({other.label or other.primary_id!r} and "
                f"{convo.label or convo.primary_id!r}). A unit has exactly "
                "one room its proactive adaptor stands in; mark one."
            )
        homes[convo.unit] = convo

    voice_by_guild, music_by_guild = _guild_destinations(conversations, by_id)

    _refuse_ambiguous_room_names(conversations)
    unit_workspace = _unit_workspaces(parsed.units, conversations, path)
    primary = sorted(unit for unit, entry in (parsed.units or {}).items() if entry.primary)
    if len(primary) > 1:
        raise PolicyError(f"multiple primary units: {', '.join(primary)}")

    if not conversations:
        raise PolicyError(
            f"{path} allows no conversations, so Nora would ingest and answer "
            "nothing. That is indistinguishable from a working Nora in a quiet "
            "group (R-5), so it is a startup error rather than a silent mute. "
            "Run `nora groups` for the ids, or delete the file to see this "
            "message again."
        )
    return Policy(
        conversations=tuple(conversations),
        dm_persons=frozenset(parsed.dm.get("persons", [])),
        _by_id=by_id,
        _voice_by_guild=voice_by_guild,
        _music_by_guild=music_by_guild,
        _unit_workspace=unit_workspace,
        units_declared=parsed.units is not None,
        _by_guild=by_guild,
        _channels=channels,
        _discovery=discovery,
        _primary=next(iter(primary), None),
    )


def _conversation_entries(
    entries: list[_ConversationEntry],
) -> tuple[list[Conversation], dict[tuple[str, str], Conversation],
           dict[tuple[str, str], Conversation]]:
    conversations: list[Conversation] = []
    by_id: dict[tuple[str, str], Conversation] = {}
    by_guild: dict[tuple[str, str], Conversation] = {}
    for entry in entries:
        persons = None if entry.persons == EVERYONE else frozenset(entry.persons)
        if entry.guild is not None:
            # A server entry expands at RUNTIME, so it cannot carry any key
            # that answers per-room: an `id`/`also_ids` is a room's, `voice`/
            # `music_channel`/`home_room`/`proactive` each name ONE room's
            # job a whole server cannot take. Refused, never silently
            # half-applied — the operator adds a per-channel entry for those.
            if entry.id is not None or entry.also_ids:
                raise PolicyError(
                    f"{entry.label or entry.guild!r} sets both guild and "
                    "id/also_ids. A server entry names the guild only; list "
                    "the channel as its own [[conversations]] entry instead."
                )
            if entry.platform != "discord":
                raise PolicyError(
                    f"{entry.label or entry.guild!r} sets guild on platform "
                    f"{entry.platform!r} — only Discord rooms are named by "
                    '"<guild_id>/<channel_id>", so only Discord has a guild '
                    "to expand."
                )
            if not _is_snowflake(entry.guild):
                raise PolicyError(
                    f"{entry.label or 'a server entry'} has guild = "
                    f"{entry.guild!r}, which is not a Discord guild id — "
                    "ASCII digits, 17-20 of them."
                )
            for flag in ("voice", "music_channel", "home_room", "proactive"):
                if getattr(entry, flag) not in (False, None):
                    raise PolicyError(
                        f"{entry.label or entry.guild!r} sets {flag} on a "
                        "server entry — that flag names ONE room's job and a "
                        "whole server cannot take it. Add a per-channel "
                        "[[conversations]] entry for it."
                    )
            convo = Conversation(
                platform=entry.platform, ids=frozenset(), persons=persons,
                label=entry.label, tools=frozenset(entry.tools),
                location=entry.location, primary_id="", unit=entry.unit,
                relevance_gate=entry.relevance_gate,
                description=entry.description, guild=entry.guild,
                ignore=frozenset(entry.ignore), ambient=frozenset(entry.ambient),
            )
            key = (entry.platform, entry.guild)
            if key in by_guild:
                raise PolicyError(
                    f"guild {entry.guild} is covered by two server entries — "
                    "the second would be unreachable, so one of the two "
                    "allowlists you think you wrote is doing nothing"
                )
            by_guild[key] = convo
            conversations.append(convo)
            continue
        if entry.ignore or entry.ambient:
            raise PolicyError(
                f"{entry.label or entry.id!r} sets ignore/ambient on a "
                "per-channel entry — those name channels of a server entry. "
                "Remove them, or admit the whole server with guild instead."
            )
        if entry.id is None:
            raise PolicyError(
                "a [[conversations]] entry needs id or guild — a room is "
                "named by its platform id, a whole Discord server by its "
                "guild id"
            )
        ids = frozenset([entry.id, *entry.also_ids])
        convo = Conversation(
            platform=entry.platform, ids=ids, persons=persons, label=entry.label,
            tools=frozenset(entry.tools), location=entry.location,
            primary_id=entry.id, unit=entry.unit,
            relevance_gate=entry.relevance_gate,
            home_room=entry.home_room, proactive=entry.proactive,
            description=entry.description, voice=entry.voice,
            music_channel=entry.music_channel,
        )
        conversations.append(convo)
        for cid in ids:
            key = (entry.platform, cid)
            if key in by_id:
                raise PolicyError(
                    f"conversation id {cid!r} on {entry.platform} is listed "
                    "twice — the second entry would be unreachable, so one of "
                    "the two allowlists you think you wrote is doing nothing"
                )
            by_id[key] = convo
    return conversations, by_id, by_guild


def _guild_destinations(
    conversations: list[Conversation], by_id: Mapping[tuple[str, str], Conversation],
) -> tuple[dict[tuple[str, str], Conversation], dict[tuple[str, str], Conversation]]:
    # ONE voice room per guild. `voice = true` claims every voice channel in a guild, so two
    # rooms claiming the same guild is not a preference to resolve — it is the
    # operator having written two different answers to "where does speech go",
    # and picking one would put a spoken plan in a room nobody chose.
    voice_by_guild: dict[tuple[str, str], Conversation] = {}
    for convo in conversations:
        if not convo.voice:
            continue
        if convo.platform != "discord":
            raise PolicyError(
                f"{convo.label or convo.primary_id!r} sets voice = true on "
                f"platform {convo.platform!r}. Voice is resolved by GUILD, and "
                "only Discord rooms have one — no other platform reaches this "
                "path at all."
            )
        guild_id, sep, channel_id = convo.primary_id.partition("/")
        if not sep or not guild_id or not channel_id:
            raise PolicyError(
                f"{convo.label or convo.primary_id!r} sets voice = true but its "
                f"id {convo.primary_id!r} is not \"<guild_id>/<channel_id>\". "
                "The guild half is what a spoken utterance is matched on, so "
                "an id without one can never be reached."
            )
        key = (convo.platform, guild_id)
        other = voice_by_guild.get(key)
        if other is not None:
            raise PolicyError(
                f"guild {guild_id} names two voice rooms "
                f"({other.label or other.primary_id!r} and "
                f"{convo.label or convo.primary_id!r}). Every voice channel in "
                "a guild speaks into exactly one room; mark one."
            )
        voice_by_guild[key] = convo

    # ONE music room per guild. Mirrors the voice block above, and for the same structural reason
    # rather than by imitation: Discord allows ONE voice connection per guild, so
    # `MusicPlayerManager` holds one player and one notify target per guild.
    # Two rooms claiming it is the operator having written two answers to
    # "where do the announcements go", and picking one would put them in a
    # room nobody chose.
    music_by_guild: dict[tuple[str, str], Conversation] = {}
    for convo in conversations:
        if convo.music_channel is None:
            continue
        if convo.platform != "discord":
            raise PolicyError(
                f"{convo.label or convo.primary_id!r} sets music_channel on "
                f"platform {convo.platform!r}. Music is a Discord voice-channel "
                "capability and is resolved by GUILD; no other platform reaches "
                "this path at all."
            )
        guild_id, sep, channel_id = convo.primary_id.partition("/")
        if not sep or not guild_id or not channel_id:
            raise PolicyError(
                f"{convo.label or convo.primary_id!r} sets music_channel but its "
                f"OWN id {convo.primary_id!r} is not \"<guild_id>/<channel_id>\". "
                "The guild half of the declaring room is what a playing session "
                "is matched on, so a room without one can never be reached."
            )
        if not _is_snowflake(convo.music_channel):
            raise PolicyError(
                f"{convo.label or convo.primary_id!r} sets music_channel = "
                f"{convo.music_channel!r}, which is not a Discord channel id. It "
                "is a bare channel snowflake — ASCII digits, 17-20 of them — in "
                "THIS room's guild. Not a \"<guild>/<channel>\" pair and not a "
                "channel name, because names are not stable ids. (A bare id from "
                "ANOTHER guild has the same shape and cannot be told apart here; "
                "`music_notify` checks the channel's actual guild at send time, "
                "which is the first moment that is knowable.)"
            )
        # The destination must NOT be a listed room. The whole reason this is a
        # field rather than a `voice = true`-shaped flag is that an
        # announcement channel is an OUTBOUND target and not a conversation —
        # `[[conversations]]` carries `persons`, `unit`, `location`,
        # `proactive`, `relevance_gate`, `home_room`, and every one of them is
        # an answer about people that a write-only channel has no business
        # having. Pointing `music_channel` at a listed room puts the
        # announcements back inside ingest and makes that argument false, so it
        # is refused rather than merely discouraged.
        destination = (convo.platform, f"{guild_id}/{convo.music_channel}")
        listed = by_id.get(destination)
        if listed is not None:
            raise PolicyError(
                f"{convo.label or convo.primary_id!r} sets music_channel = "
                f"{convo.music_channel}, but that channel is itself a listed "
                f"conversation ({listed.label or listed.primary_id!r}). An "
                "announcement channel is written to and never read from, so it "
                "must not be a room: a room carries persons/unit/location/"
                "proactive answers that mean nothing for it, and Nora would "
                "ingest whatever else is said there. Point it at a channel that "
                "is not in this file — or omit it, which announces where each "
                "session started."
            )
        key = (convo.platform, guild_id)
        other = music_by_guild.get(key)
        if other is not None:
            raise PolicyError(
                f"guild {guild_id} names two music channels "
                f"({other.music_channel} on {other.label or other.primary_id!r} "
                f"and {convo.music_channel} on "
                f"{convo.label or convo.primary_id!r}). A guild has one voice "
                "connection and one player, so its announcements land in exactly "
                "one channel; keep one."
            )
        music_by_guild[key] = convo
    return voice_by_guild, music_by_guild


def _check_space_units(
    conversations: list[Conversation], spaces: Mapping[tuple[str, str], Conversation],
) -> None:
    for room in conversations:
        space = spaces.get((room.platform, room.primary_id.partition("/")[0]))
        if room.platform != "discord" or space is None or "/" not in room.primary_id:
            continue
        if room.unit != space.unit:
            raise PolicyError(
                f"channel {room.primary_id!r} ({room.label}) names unit {room.unit!r}, "
                f"but its server names {space.unit!r}"
            )


def _refuse_ambiguous_room_names(conversations: list[Conversation]) -> None:
    """Room labels and network addresses must name one thing within a unit."""
    seen: dict[tuple[str, str], Conversation] = {}
    networks = {name.casefold(): key for key, name in PLATFORM_NAMES.items()}
    networks.update((c.platform.casefold(), c.platform) for c in conversations)
    for convo in conversations:
        # Same case and spacing fold as the room tools' resolver.
        name = _fold(convo.label)
        key = (convo.unit, name)
        other = seen.get(key)
        if other is not None:
            raise PolicyError(
                f"unit {convo.unit!r} has duplicate room names "
                f"({other.label!r} on {other.platform}:{other.primary_id!r} and "
                f"{convo.label!r} on {convo.platform}:{convo.primary_id!r}). "
                "Room names must be unique after case and spacing are folded."
            )
        seen[key] = convo

    for convo in conversations:
        network = networks.get(_fold(convo.label))
        if network is None:
            continue
        other = next((c for c in conversations if c.unit == convo.unit
                      and c.platform == network and c is not convo), None)
        if convo.platform == network and other is None:
            continue
        conflict = (
            f"; it conflicts with {other.label!r} on "
            f"{other.platform}:{other.primary_id!r}" if other is not None else ""
        )
        raise PolicyError(
            f"unit {convo.unit!r} uses reserved network name {convo.label!r} "
            f"for {convo.platform}:{convo.primary_id!r}{conflict}. A network "
            "name may label only its own network's sole room in the unit."
        )


def _unit_workspaces(
    units: Mapping[str, _UnitEntry] | None,
    conversations: list[Conversation],
    path: Path,
) -> dict[str, str]:
    """unit -> Nora workspace, from the `[units]` table.

    ABSENT table: `{}`, and `Policy.workspace_of` answers `DEFAULT_WORKSPACE`
    for every unit — the policy that existed before the hierarchy keeps
    loading unchanged. PRESENT: it must cover every room's unit. A room whose
    unit has no entry would belong to no workspace, which means no Honcho
    workspace could be named for it, so it is a startup error rather than a
    guess (R-5's refuse-to-start shape). A declared unit may temporarily hold
    no rooms: its workspace is admitted at boot so removing its last room and
    adding a room back can both reload without changing workspace bindings."""
    if units is None:
        return {}
    used = {convo.unit for convo in conversations}
    missing = sorted(used - set(units))
    if missing:
        raise PolicyError(
            f"{path} declares [units] but not {missing}. Once the table exists "
            "every unit a room uses must name its workspace — add "
            f'[units.{missing[0]}] workspace = "..." — or delete [units] '
            "entirely to put every unit in the one implicit workspace."
        )
    return {unit: entry.workspace for unit, entry in units.items()}
