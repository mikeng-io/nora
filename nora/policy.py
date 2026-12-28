"""Load the file policy and provide its registered resources and access answers."""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from nora._file_access import check_file_direct, check_file_room
from nora._policy_listings import (
    EVERYONE,
    NamedListing,
    UnitEntry,
    named_ids,
    primary_settings,
    role_listings,
)
from nora._policy_listings import PolicyError as PolicyError
from nora.domain.access_contract import Statement, expand
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult, allowed, check_denied
from nora.domain.ports import ChannelDirectory
from nora.domain.resource_registry import (
    Conversation as Conversation,
)
from nora.domain.resource_registry import (
    DiscoveredRooms,
    PolicyRegistry,
    readable_key,
)
from nora.domain.resource_registry import (
    fold_room_name as _fold,
)
from nora.domain.self_presence import PLATFORM_NAMES
from nora.persons import names_private_chat

log = logging.getLogger("nora.policy")


#: A Discord snowflake is a 64-bit id — 17-20 decimal digits in practice. The
#: length bound is a sanity check on a hand-copied value, not a parser.
_SNOWFLAKE_DIGITS = range(17, 21)


def _is_snowflake(value: str) -> bool:
    """Require ASCII decimal IDs because isdigit also accepts superscripts and non-ASCII digits."""
    return (
        value.isascii()
        and value.isdecimal()
        and len(value) in _SNOWFLAKE_DIGITS
    )


@dataclass(frozen=True)
class Policy:
    """The registered resources and expanded access statements for one file snapshot."""

    conversations: tuple[Conversation, ...]
    dm_persons: frozenset[str] = frozenset()
    _by_id: dict[tuple[str, str], Conversation] = field(repr=False, default_factory=dict)
    _voice_by_guild: dict[tuple[str, str], Conversation] = field(
        repr=False, default_factory=dict,
    )
    _music_by_guild: dict[tuple[str, str], Conversation] = field(
        repr=False, default_factory=dict,
    )
    #: The units table's units; None without one, when a unit exists where a room names it.
    declared_units: frozenset[str] | None = None
    # `(platform, guild_id)` -> the whole-server `[[conversations]]` entry that
    # covers it (a `Conversation` with `guild` set, never a room).
    _by_guild: dict[tuple[str, str], Conversation] = field(
        repr=False, compare=False, default_factory=dict,
    )
    _channels: ChannelDirectory | None = field(repr=False, compare=False, default=None)
    _discovery: DiscoveredRooms | None = field(repr=False, compare=False, default=None)
    _primary: str | None = field(repr=False, compare=False, default=None)
    _admin_persons: frozenset[str] = field(repr=False, default=frozenset())
    _direct_tools: frozenset[str] = field(repr=False, default=frozenset())
    _unit_names: Mapping[str, str] = field(repr=False, default_factory=dict)
    # The statements on record, where the rooms come from the tables; None expands the listings.
    _recorded: frozenset[Statement] | None = field(repr=False, compare=False, default=None)
    # Servers that take only the channels given to them, which a file cannot say.
    _given_spaces: Mapping[tuple[str, str], Conversation] = field(
        repr=False, compare=False, default_factory=dict)
    statements: frozenset[Statement] = field(repr=False, compare=False, init=False)
    registry: PolicyRegistry = field(repr=False, compare=False, init=False)

    def __post_init__(self) -> None:
        registry = PolicyRegistry(
            self.conversations, units=self.declared_units,
            declared_ids=self._by_id, spaces=self._by_guild,
            voice_rooms=self._voice_by_guild, music_rooms=self._music_by_guild,
            channels=self._channels, discovery=self._discovery, primary=self._primary,
            direct_tools=self._direct_tools, given_spaces=self._given_spaces,
        )
        statements = self._recorded
        if statements is None:
            listings = role_listings(self.conversations, self.dm_persons, self._admin_persons)
            statements = expand(listings, registry).statements
        registry.register_direct_rooms(statements)
        object.__setattr__(self, "statements", statements)
        object.__setattr__(self, "registry", registry)

    async def refresh(self) -> None:
        """Have the rooms as they are on record now. Whoever lets somebody in by them, and asks
        access nothing, awaits it first. A policy of its own has no record behind it."""

    def location_unit(self, platform: str, conversation_id: str) -> str | None:
        """A room's unit where location may be told in the room, else None."""
        room = self.conversation(platform, conversation_id)
        return room.unit or None if room is not None and room.location is True else None

    def conversation(self, platform: str, conversation_id: str) -> Conversation | None:
        return self.registry.conversation(platform, conversation_id)

    def rooms(self) -> tuple[Conversation, ...]:
        return self.registry.rooms()

    def shows_self_in(self, platform: str, conversation_id: str) -> bool:
        """Unit history may include location disclosures. Hide it from unknown rooms and from
        untrusted rooms sharing a unit with trusted ones."""
        convo = self.conversation(platform, conversation_id)
        if convo is None or not convo.unit:
            return False
        return convo.location or True not in self.registry.location_flags(convo.unit)

    def shows_self_to_unit(self, unit: str) -> bool:
        """Require uniform location trust because unit prompts can reach every room in the unit."""
        return len(self.registry.location_flags(unit)) == 1

    def unit_name(self, unit: str) -> str:
        """What people are shown a unit as: the name the file gives it, else its key."""
        return self._unit_names.get(unit) or readable_key(unit)

    def units(self) -> tuple[str, ...]:
        """The units used by the file's rooms or spaces."""
        return self.registry.units()

    def voice_room(self, platform: str, guild_id: str) -> Conversation | None:
        """None refuses voice routing because no room explicitly accepts the guild's speech."""
        return self.registry.voice_room(platform, guild_id)

    def music_channel_for(self, platform: str, guild_id: str) -> str | None:
        """None uses the session's starting channel for music. For voice_room it refuses speech."""
        return self.music_channels(platform).get(guild_id)

    def music_channels(self, platform: str) -> Mapping[str, str]:
        """Every server's channel for music announcements: the one place to ask, for which room
        of the server named it is told only by a file."""
        return self.registry.music_channels(platform)

    def home_rooms(self) -> dict[str, Conversation]:
        """Omit units without a declared home because guessing would choose an unauthorized
        audience."""
        return self.registry.home_rooms()

    def proactive_allowed(self, *, platform: str, conversation_id: str) -> bool:
        """Require a listed, opted-in room at fire time. The owner is Nora's peer rather than a
        mapped person, so missing and unflagged rooms both deny."""
        convo = self.conversation(platform, conversation_id)
        return convo is not None and convo.proactive

    def check_room(
        self, platform: str, conversation_id: str, person_id: str | None, permit: str, *,
        suspended: bool = False,
    ) -> CheckResult:
        return check_file_room(
            self, platform, conversation_id, person_id, permit, suspended=suspended,
        )

    def is_allowed(self, *, platform: str, conversation_id: str, person_id: str | None) -> bool:
        """Whether the given sender may speak in this registered room."""
        return self.check_room(platform, conversation_id, person_id, "speak").allowed

    def may_direct(self, person_id: str, *, suspended: bool) -> bool:
        """Whether this person may have a private conversation: `direct` on the primary unit."""
        return check_file_direct(self, person_id, suspended=suspended)


def permissive_policy() -> Policy:
    """Allow synthetic senders and rooms only in offline and evaluation harnesses. Production
    must never reach this."""
    return _PermissivePolicy(conversations=())


@dataclass(frozen=True)
class _PermissivePolicy(Policy):
    # Retain synthesized conversations so unit enumeration includes rooms already used by the
    # harness.
    _seen: dict = field(default_factory=dict)

    def conversation(self, platform: str, conversation_id: str) -> Conversation:
        key = (platform, conversation_id)
        if key in self._seen:
            return self._seen[key]
        convo = Conversation(
            platform=platform, ids=frozenset({conversation_id}), persons=None,
            primary_id=conversation_id,
            ambient=True,
        )
        self._seen[key] = convo
        return convo

    def check_room(
        self, platform: str, conversation_id: str, person_id: str | None, permit: str, *,
        suspended: bool = False,
    ) -> CheckResult:
        self.conversation(platform, conversation_id)
        if suspended:
            return check_denied()
        return allowed() if person_id is None or permit in ("speak", "view") else check_denied()

    def is_allowed(self, *, platform: str, conversation_id: str, person_id: str | None) -> bool:
        return True

    def voice_room(self, platform: str, guild_id: str) -> Conversation:
        """Use a synthetic voice room because None refuses speech and a fabricated channel ID could
        look real. Inherit the music default because None falls back to the starting channel."""
        return self.conversation(platform, f"{guild_id}/voice")


    def rooms(self) -> tuple[Conversation, ...]:
        """The rooms admitted so far — the only ones a synthesized policy
        can honestly name."""
        return tuple(self._seen.values())

    def proactive_allowed(self, *, platform: str, conversation_id: str) -> bool:
        """Allow synthetic proactive deliveries without inventing home rooms."""
        return True


class _ConversationEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    platform: str
    # `None` only on a `guild` entry, which names the whole server instead
    # (see `Conversation.guild`); every other entry still requires it.
    id: str | None = None
    # A WHOLE DISCORD SERVER, by its one guild id. Every room-channel of the
    # guild becomes a room of this entry's `unit` at runtime — the file never
    # Ignores name channels; ambient grants a room, a whole guild or named channels.
    guild: str | None = None
    ignore: list[str] = Field(default_factory=list)
    ambient: StrictBool | list[str] = False
    # Keep aliases because Telegram changes chat IDs on supergroup upgrades and reports the old
    # mapping only once.
    also_ids: list[str] = Field(default_factory=list)
    label: str = ""
    persons: list[str] | str = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    # Keep disclosure strict unless the room explicitly enables location trust.
    location: bool = False
    # Restrict cross-room relay to rooms in the same social unit.
    unit: str = "nora"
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

    @model_validator(mode="before")
    @classmethod
    def _require_ambient_key(cls, data: object) -> object:
        if isinstance(data, dict) and "relevance_gate" in data:
            raise ValueError("relevance_gate has been removed; use ambient")
        return data

    @field_validator("music_channel")
    @classmethod
    def _blank_music_channel_is_absent(cls, value: str | None) -> str | None:
        """Normalize blank destinations to None before channel ID validation."""
        if value is None:
            return None
        return value.strip() or None

    @field_validator("description")
    @classmethod
    def _blank_description_is_absent(cls, value: str | None) -> str | None:
        """Normalize blank descriptions to None so presence checks have one absence value."""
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
        return named_ids(value) if isinstance(value, list) else value


class _PolicyFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "deny"
    dm: NamedListing = Field(default_factory=NamedListing)
    admin: NamedListing = Field(default_factory=NamedListing)
    conversations: list[_ConversationEntry] = Field(default_factory=list)
    # `None` — the table is ABSENT: a unit exists where a room names it. Present, it must be
    # complete; see `load_policy`.
    units: dict[str, UnitEntry] | None = None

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


def bound_in(text: str) -> tuple[frozenset[str], dict[tuple[str, str], str]]:
    """The units a policy file has, and the unit of each room and server by platform and id. For a
    text that was read before, so nothing is refused; one that is no policy binds nothing."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return frozenset(), {}
    entries, units = data.get("conversations"), data.get("units")
    default = _ConversationEntry.model_fields["unit"].default
    places = {
        (str(entry.get("platform", "")), named): str(entry.get("unit", default))
        for entry in (entries if isinstance(entries, list) else []) if isinstance(entry, dict)
        for named in (entry.get("id"), entry.get("guild"), *(entry.get("also_ids") or ()))
        if isinstance(named, str)}
    return frozenset(units if isinstance(units, dict) else ()) | {*places.values()}, places


def load_policy(
    path: Path, *, channels: ChannelDirectory | None = None,
    discovery: DiscoveredRooms | None = None, source: bytes | None = None,
) -> Policy:
    path = Path(path).expanduser()
    if source is None and not path.exists():
        raise PolicyError(
            f"policy file not found: {path}. Nora refuses to start without one "
            "rather than running mute — see policy.example.toml, and "
            "`nora groups` for the conversation ids to put in it."
        )
    try:  # `source`: the bytes already read, so what is parsed is what is recorded
        data = tomllib.loads((path.read_bytes() if source is None else source).decode())
    except tomllib.TOMLDecodeError as exc:
        raise PolicyError(f"invalid TOML in {path}: {exc}") from exc
    if dropped := _drop_removed_keys(data):
        log.warning("%s holds keys that do nothing and can be taken out: %s",
                    path.name, ", ".join(dropped))
    try:
        parsed = _PolicyFile.model_validate(data)
    except ValidationError as exc:
        # Without the rejected values: a misplaced one may be somebody's number.
        raise PolicyError("\n".join(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        )) from None

    conversations, by_id, by_guild = _conversation_entries(parsed.conversations)
    _check_space_units(conversations, by_guild)

    # Labels keep raw conversation ids off model-facing room addresses.
    for convo in conversations:
        if not convo.label:
            raise PolicyError(
                f"{convo.platform}:{convo.primary_id!r} has no label. Every "
                "allowed room needs one: it is what every model-facing "
                "render calls the room, and two unlabelled rooms would "
                "otherwise render as the same room. Add "
                f'label = "..." to this conversation in {path}.'
            )

    # Reject multiple homes because selecting one implicitly would choose a disclosure audience.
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
    _require_declared_units(parsed.units, conversations, path)
    primary, direct_tools = primary_settings(
        parsed.units, {convo.unit for convo in conversations},
        parsed.dm.persons, parsed.admin.persons,
    )

    # A file that allows nothing yet is a first set-up: she runs and answers nobody
    # (docs/design/identity/access.md «Evaluation»).
    return Policy(
        conversations=tuple(conversations),
        dm_persons=frozenset(parsed.dm.persons),
        _by_id=by_id,
        _voice_by_guild=voice_by_guild,
        _music_by_guild=music_by_guild,
        declared_units=None if parsed.units is None else frozenset(parsed.units),
        _by_guild=by_guild,
        _channels=channels,
        _discovery=discovery,
        _primary=primary,
        _admin_persons=frozenset(parsed.admin.persons),
        _direct_tools=direct_tools,
        _unit_names={key: unit.name for key, unit in (parsed.units or {}).items() if unit.name},
    )


def _drop_removed_keys(data: dict[str, object]) -> list[str]:
    """Delete the key no unit has any more from a parsed file, and return where it was."""
    units = data.get("units")
    return [f"units.{key}.workspace" for key, unit in units.items()
            if isinstance(unit, dict) and unit.pop("workspace", None) is not None
            ] if isinstance(units, dict) else []


def _conversation_entries(
    entries: list[_ConversationEntry],
) -> tuple[list[Conversation], dict[tuple[str, str], Conversation],
           dict[tuple[str, str], Conversation]]:
    conversations: list[Conversation] = []
    by_id: dict[tuple[str, str], Conversation] = {}
    by_guild: dict[tuple[str, str], Conversation] = {}
    for entry in entries:
        if entry.platform == PORTAL:
            raise PolicyError(
                "a [[conversations]] entry names the portal. A portal room is its "
                "person's own and is never listed. Remove the entry."
            )
        persons = None if entry.persons == EVERYONE else frozenset(entry.persons)
        if entry.guild is not None:
            # Disallow room-specific fields because a server entry expands into multiple rooms at
            # runtime.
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
                ambient=entry.ambient is True,
                description=entry.description, guild=entry.guild,
                ignore=frozenset(entry.ignore),
                ambient_channels=frozenset(entry.ambient if isinstance(entry.ambient, list)
                                           else ()),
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
        # First of the entry's checks, because the others name it by its id: somebody's number.
        named = (entry.id or "", *entry.also_ids)
        if any(names_private_chat(entry.platform, cid) for cid in named):
            raise PolicyError(
                f"a {entry.platform} [[conversations]] entry names a private chat. "
                "An entry is a room, which others in its unit may be allowed to "
                "view; a private chat is only ever its person's. Remove the entry."
            )
        if entry.ignore or isinstance(entry.ambient, list):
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
            ambient=entry.ambient,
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
    # Allow only one voice room per guild because it claims speech from every guild voice channel.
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

    # Discord allows one voice connection per guild, so MusicPlayerManager has
    # one player and one notify target there. Refuse two announcement rooms
    # because there is no operator-selected destination between them.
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
        # A listed room enters ingest, which would let Nora read the outbound
        # announcement channel. Keep the announcement destination outside the
        # room list so it carries no settings about people or what Nora reads.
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
        if room.platform != "discord":
            continue
        guild_ids = {cid.split("/", 1)[0] for cid in room.ids if "/" in cid}
        if len(guild_ids) > 1:
            raise PolicyError(
                f"channel {room.primary_id!r} ({room.label}) names multiple servers: "
                f"{', '.join(sorted(guild_ids))}"
            )
        for guild_id in guild_ids:
            space = spaces.get((room.platform, guild_id))
            if space is None:
                continue
            if room.unit != space.unit:
                raise PolicyError(
                    f"channel {room.primary_id!r} ({room.label}) names unit {room.unit!r}, "
                    f"but its server names {space.unit!r}"
                )
            if room.persons is not None and (
                space.persons is None or not space.persons <= room.persons
            ):
                raise PolicyError(
                    f"channel {room.primary_id!r} ({room.label}) "
                    "has a narrower persons listing than its server"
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


def _require_declared_units(
    units: Mapping[str, UnitEntry] | None,
    conversations: list[Conversation],
    path: Path,
) -> None:
    """With a units table, every room's unit has to be in it."""
    if units is None:
        return
    used = {convo.unit for convo in conversations}
    missing = sorted(used - set(units))
    if missing:
        raise PolicyError(
            f"{path} declares [units] but not {missing}. Once the table exists "
            "every unit a room uses must be in it — add "
            f"[units.{missing[0]}] — or delete [units] entirely."
        )
