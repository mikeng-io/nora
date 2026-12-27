"""The file's named role listings and primary-unit settings."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.domain.access_contract import (
    ANYONE,
    Admin,
    Identity,
    PrivateConversationUser,
    RoleListing,
    RoomUser,
)
from nora.domain.resource_registry import Conversation, room_address, space_address

EVERYONE = "*"
#: The one workspace of a file without a units table.
DEFAULT_WORKSPACE = "default"
_WORKSPACE_NAME = re.compile(r"^[a-zA-Z0-9_-]+$")


class PolicyError(Exception):
    """A policy problem that refuses the file."""


def named_ids(values: list[str]) -> list[str]:
    if any(not pid.strip() or pid != pid.strip() or pid == EVERYONE for pid in values):
        raise ValueError("persons must contain non-blank, trimmed identity ids")
    return values


class NamedListing(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    persons: list[str] = Field(default_factory=list)
    _check_persons = field_validator("persons")(named_ids)


class UnitEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Accepted from older files and read by nothing but the migration to the instance; empty is
    #: a unit that names none, which no older file had.
    workspace: str = ""
    primary: bool = Field(default=False, strict=True)
    #: What people are shown it as. Nora's own words go by the key.
    name: str | None = Field(default=None, max_length=60)
    direct_tools: list[str] | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or not value.isprintable()):
            raise ValueError("a unit's name must be one line of visible text")
        return None if value is None else value.strip()

    @field_validator("workspace")
    @classmethod
    def _check_workspace(cls, value: str) -> str:
        if not _WORKSPACE_NAME.match(value):
            raise ValueError(
                f"workspace {value!r} must match ^[a-zA-Z0-9_-]+$"
            )
        return value


def primary_settings(
    units: Mapping[str, UnitEntry] | None, room_units: set[str],
    dm: list[str], admin: list[str],
) -> tuple[str | None, frozenset[str]]:
    entries = units or {}
    names = sorted(unit for unit, entry in entries.items() if entry.primary)
    if len(names) > 1:
        raise PolicyError(f"multiple primary units: {', '.join(names)}")
    declared = set(units) if units is not None else room_units
    required = [table for table, people in (("[dm]", dm), ("[admin]", admin)) if people]
    primary = next(iter(names), None)
    if primary is None and required:
        if len(declared) > 1:
            raise PolicyError(f"{', '.join(required)} requires primary = true on one unit")
        primary = next(iter(declared), None)
    for unit, entry in entries.items():
        if entry.direct_tools is not None and unit != primary:
            raise PolicyError(f"[units.{unit}].direct_tools may only be set on the primary unit")
    primary_entry = entries.get(primary) if primary is not None else None
    tools = primary_entry.direct_tools if primary_entry is not None else None
    return primary, frozenset(tools or ())


def role_listings(
    conversations: Iterable[Conversation], dm: Iterable[str], admins: Iterable[str],
) -> Iterable[RoleListing]:
    for convo in conversations:
        address = (
            space_address(convo.platform, convo.guild) if convo.guild
            else room_address(convo.platform, convo.primary_id or min(convo.ids, default=""))
        )
        if convo.persons is None:
            yield RoomUser(ANYONE, address)
        else:
            yield from (RoomUser(Identity(person), address) for person in convo.persons)
    yield from (PrivateConversationUser(Identity(person)) for person in dm)
    yield from (Admin(Identity(person)) for person in admins)
