"""The `management` operations on groups, servers and rooms as they cross, and what `resources`
tells besides to whoever may make them (`docs/design/identity/resources.md`)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from nora.people.app.registry_reads import Managed
from nora.people.app.registry_stage import Effects, RegistryAsked, Setting
from nora.web.v1 import PersonRef


def _trimmed(value: str) -> str:
    if value != value.strip():
        raise ValueError("has a blank at its ends")
    return value


_Named = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_trimmed)]
_Words = StringConstraints(
    strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")
_Line = StringConstraints(
    strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
_Name = Annotated[str, _Words]
_Revision = Annotated[str, Field(min_length=1, max_length=64, description=(
    "The `revision` that `resources` showed. Another one there now refuses the change as "
    "`stale_revision`, with the current one."))]
_Confirmed = Annotated[str | None, Field(default=None, min_length=1, max_length=64, description=(
    "The `digest` of the `effects` that `unconfirmed` told, sent with the same `id` once somebody "
    "said yes to them. Where they became others meanwhile it asks again."))]


class _RegistryOperation(BaseModel):
    """The actor is always whoever is signed in. Each needs `manage_rooms`, and is refused as
    `at_host` where the host's file holds the rooms."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID


class AddUnitOperation(_RegistryOperation):
    """Adds a group of people; needs `manage_rooms` on the instance. The first is the primary one,
    and whoever makes it may talk with Nora there and in private if they may manage grants."""

    kind: Literal["add_unit"]
    name: _Name


class _Add(_RegistryOperation):
    platform: Literal["signal", "discord", "whatsapp", "instagram", "telegram"]
    native_id: Annotated[_Named, Field(description=(
        "The platform's own id of the group, of a Discord channel as `server/channel`."))]
    unit: Annotated[_Named, Field(description="The unit it is added to, by its id.")]
    name: Annotated[_Name | None, Field(description=(
        "What Nora calls it. Null: as its platform does."))] = None
    confirmed: _Confirmed


class AddRoomOperation(_Add):
    """Adds a room by its platform's id. It waits for a sign from inside, and until then nothing is
    recorded or answered there; a channel of a server that is registered does not wait. One that was
    taken away from this unit comes back with it, as `restore_resource` brings it."""

    kind: Literal["add_room"]


class AddSpaceOperation(_Add):
    """Adds a server, which takes only the channels it is given until it is told otherwise; needs
    `manage_rooms` on the instance."""

    kind: Literal["add_space"]


class _OnResource(_RegistryOperation):
    subject: Annotated[_Named, Field(description="A resource id, as `resources` gives it.")]
    revision: _Revision


class ResourceSettings(BaseModel):
    """Only what is named is changed. Null sets a name or a purpose back to none, and a setting of a
    room back to what its server has."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: Annotated[_Name | None, Field(description=(
        "What Nora calls it, its own within the unit; of a unit, its name."))] = None
    purpose: Annotated[str, _Line] | None = None
    ambient: bool | None = None
    location_disclosure: Annotated[bool | None, Field(description=(
        "Needs `manage_rooms` on the instance."))] = None
    tools: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=64)]] | None,
        Field(max_length=100, description=(
            "The tool servers it may use, of those the instance has. Needs `manage_rooms` on the "
            "instance."))] = None
    home_room: Annotated[bool | None, Field(description=(
        "The one room she acts from for its unit: the one before stops being it. Needs "
        "`manage_rooms` on what the room lies in, as `voice` does."))] = None
    proactive: bool | None = None
    voice: Annotated[bool | None, Field(description=(
        "The one room of its server that hears its voice channels."))] = None
    takes_new_channels: Annotated[bool | None, Field(description=(
        "Of a server: whether a channel that appears becomes a room. Off, it keeps those it has."
    ))] = None

    @model_validator(mode="after")
    def _something(self) -> ResourceSettings:
        if not self.model_fields_set:
            raise ValueError("names no setting")
        return self


class ChangeResourceOperation(_OnResource):
    """Changes how a group, a server or a room is set."""

    kind: Literal["change_resource"]
    set: ResourceSettings


class MoveResourceOperation(_OnResource):
    """Puts a room, or a server with its rooms, into another unit; needs `manage_rooms` on the
    instance. What was said stays with the unit it leaves. Refused as `loses_denial` where a denial
    of it would end, and as `opens_history` where it shows somebody what they could not see."""

    kind: Literal["move_resource"]
    unit: _Named
    confirmed: _Confirmed


class RemoveResourceOperation(_OnResource):
    """Takes away a room, a server or an empty unit: nothing more is recorded or answered there, its
    history stays, and it comes back only when somebody asks. What anyone may do there ends;
    every other statement stays and applies to nothing. The primary unit is never taken away."""

    kind: Literal["remove_resource"]
    confirmed: _Confirmed


class RestoreResourceOperation(_OnResource):
    """Brings back what was taken away, in the unit that had it. A room or a server is closed and
    waits for a sign from inside as if it were new; what a member list gave there ends. It keeps
    the name it had."""

    kind: Literal["restore_resource"]
    confirmed: _Confirmed


RegistryOperation = (
    AddUnitOperation | AddRoomOperation | AddSpaceOperation | ChangeResourceOperation
    | MoveResourceOperation | RemoveResourceOperation | RestoreResourceOperation)
REGISTRY_MODELS: tuple[tuple[str, type[BaseModel]], ...] = (
    ("add_unit", AddUnitOperation), ("add_room", AddRoomOperation),
    ("add_space", AddSpaceOperation), ("change_resource", ChangeResourceOperation),
    ("move_resource", MoveResourceOperation), ("remove_resource", RemoveResourceOperation),
    ("restore_resource", RestoreResourceOperation),
)


def registry_asked(body: RegistryOperation) -> RegistryAsked:
    """The typed request behind one body."""
    told = body.model_dump(exclude={"id", "set"})
    settings: Mapping[Setting, object] = {}
    if isinstance(body, ChangeResourceOperation):
        settings = body.set.model_dump(exclude_unset=True)  # type: ignore[assignment]
    return RegistryAsked(id=str(body.id), settings=settings, **told)


_Action = Literal[
    "speak", "view", "manage_members", "manage_grants", "manage_rooms", "delegate"]


class EffectsItem(BaseModel):
    """What a change does besides. It is told before the change is made, and again with it."""

    new_people: int | None = Field(description=(
        "People who are new to the unit and come in with it. Null: nobody can tell how many."))
    anyone_loses: list[Literal["speak", "view"]] = Field(description=(
        "What anyone at all may do there now, and no longer."))
    listed_people_lose: int = Field(description=(
        "How many people lose what a member list gave them there."))
    reminders: int = Field(description="Reminders that were still to be given there.")
    home_room: bool = Field(description="Whether the unit it leaves has no home room afterwards.")
    others_can_join: bool | None = Field(description=(
        "Whether others can come in by it whom nobody lets in. Null: nobody can tell."))
    gained: list[_Action] = Field(description=(
        "Of a move: what somebody may do there from then on by the unit it goes to."))
    lost: list[_Action] = Field(description="And what somebody no longer may.")
    digest: str = Field(description="Names just these effects of this request, for `confirmed`.")
    room_count: int = Field(description="The rooms of the server that go with it.")
    history_stays: bool = Field(description=(
        "Whether what was said there stays with the unit it leaves."))


def effects_item(effects: Effects | None) -> dict[str, Any] | None:
    return None if effects is None else {
        "new_people": effects.new_people, "anyone_loses": list(effects.anyone_loses),
        "listed_people_lose": effects.listed_people_lose, "reminders": effects.reminders,
        "home_room": effects.home_room, "room_count": effects.rooms,
        "history_stays": effects.history_stays, "others_can_join": effects.others_can_join,
        "gained": list(effects.gained), "lost": list(effects.lost), "digest": effects.digest}


class ServerSettingsItem(BaseModel):
    """What the rooms of a server have unless they have their own."""

    takes_new_channels: bool
    ambient: bool
    location_disclosure: bool
    tools: list[str]


class WaitingItem(BaseModel):
    """Since when it waits for a sign from inside, and who added it."""

    since: datetime
    by: PersonRef
    member_list: bool = Field(description=(
        "Whether its platform's member list can give the sign, by showing an account of whoever "
        "added it. Without one, somebody who manages rooms there says so in the room."))


class ToolServerItem(BaseModel):
    id: str
    name: str


def managed_fields(told: Managed | None) -> dict[str, Any]:
    """What `resources` shows of one resource to whoever may manage rooms on it."""
    if told is None:
        return {}
    server, waits = told.server, told.waiting
    return {
        "revision": told.revision, "label": told.label,
        "server": None if server is None else {
            "takes_new_channels": server.takes_new_channels, "ambient": server.ambient,
            "location_disclosure": server.location, "tools": list(server.tools)},
        "own": None if told.own is None else list(told.own),
        "waiting": None if waits is None else {
            "since": waits.since, "by": {"id": waits.by[0], "name": waits.by[1]},
            "member_list": waits.listed},
        "removed": told.removed or None,
        "words_inside": told.words_inside or None,
        "tool_servers": None if told.tool_servers is None else [
            {"id": key, "name": name} for key, name in told.tool_servers]}
