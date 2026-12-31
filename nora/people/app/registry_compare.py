"""Where `policy.toml` and the registry's rows differ. Every line names keys and ids alone, never
what a room or a server is called, and nothing of a person."""

from __future__ import annotations

from collections.abc import Collection, Iterable

from nora.domain.access_contract import ResourceAddress, ResourceKind
from nora.domain.ports import ChannelDirectory
from nora.domain.registry_rows import RegistryRefusedError, RegistryRows, row_differences
from nora.domain.resource_registry import (
    ChannelObservation,
    DiscoveredRooms,
    space_address,
    unit_address,
)
from nora.people.app.registry_from_file import rows_from_policy
from nora.people.app.registry_policy import policy_from_rows
from nora.policy import Policy

SOURCES = ("the file", "the rows")


def registry_differences(
    policy: Policy, rows: RegistryRows, observed: Collection[ChannelObservation],
    channels: ChannelDirectory,
) -> list[str]:
    """What the rows hold otherwise than the file, and what is answered otherwise from them, over
    the same channels. Whom the file lists is not compared: the statements on record say that. A
    row marked as removed says nothing about now."""
    rows = rows.without_removed()
    try:
        found = row_differences(rows_from_policy(policy, observed), rows, names=SOURCES)
    except RegistryRefusedError as exc:
        found = list(exc.reasons)
    discovery = DiscoveredRooms()
    discovery.restore(observed)
    built = policy_from_rows(rows, policy.statements, channels=channels, discovery=discovery)
    ids = {("discord", f"{row.guild_id}/{row.channel_id}") for row in observed}
    return found + _answer_differences(policy, built, ids)


def _answer_differences(
    file: Policy, rows: Policy, native_ids: Iterable[tuple[str, str]],
) -> list[str]:
    """Where the two answer differently, asked also what each of `native_ids` means."""
    ids = set(native_ids)
    ids |= {(room.platform, cid) for policy in (file, rows)
            for room in policy.rooms() for cid in room.ids}
    one, other = _answers(file, ids), _answers(rows, ids)
    found = [f"{key}: differs" for key in one.keys() & other.keys() if one[key] != other[key]]
    found += [f"{key}: only in {SOURCES[key in other]}" for key in one.keys() ^ other.keys()]
    return sorted(found)


def _answers(policy: Policy, ids: Collection[tuple[str, str]]) -> dict[str, object]:
    registry = policy.registry
    # A file cannot name a server without taking all its channels: its rooms are in the unit then.
    given = {space_address(*space): unit_address(registry.space_unit(*space) or "")
             for space in registry.given_spaces()}
    # A direct room's key is a person's id, a name where people come from a file. All of them are
    # one answer.
    described = registry.described()
    answers: dict[str, object] = {"direct rooms": frozenset(
        held for held, _ in described if held.address.kind is ResourceKind.DIRECT_ROOM)}
    for held, room in described:
        if held.address.kind is ResourceKind.DIRECT_ROOM:
            continue
        if held.address in given:
            continue
        where = _called(held.address)
        answers[f"{where} parent"] = (
            held.parent if held.parent is None else given.get(held.parent, held.parent))
        answers[f"{where} retired"] = held.retired
        if room is not None:
            answers |= {f"{where} {setting}": getattr(room, setting) for setting in SETTINGS}
    units = {address.key for held in registry.registered()
             if (address := held.address).kind is ResourceKind.UNIT}
    servers = {(platform, guild) for platform, guild, _ in registry.spaces()}
    servers |= {(platform, cid.partition("/")[0]) for platform, cid in ids if "/" in cid}
    homes = registry.home_rooms()
    for unit in units:
        answers |= {
            f"unit {unit} name": policy.unit_name(unit),
            f"unit {unit} tells across rooms": policy.tells_across_rooms(unit),
            f"unit {unit} location flags": registry.location_flags(unit),
            f"unit {unit} home": homes[unit].primary_id if unit in homes else None,
            f"unit {unit} unsettled": registry.unsettled(unit),
        }
    for platform, guild in servers:
        voice = policy.voice_room(platform, guild)
        answers |= {
            f"server {platform} {guild} unit": (
                None if (platform, guild) in registry.given_spaces()
                else registry.space_unit(platform, guild)),
            f"server {platform} {guild} voice": voice.primary_id if voice is not None else None,
            f"server {platform} {guild} music": policy.music_channel_for(platform, guild),
        }
    for platform, cid in ids:
        answers[f"id {platform} {cid} room"] = registry.room_resource(platform, cid)
        answers[f"id {platform} {cid} in a space"] = registry.in_space(platform, cid)
        answers[f"id {platform} {cid} shows herself"] = policy.shows_self_in(platform, cid)
    return answers | {
        "primary unit": registry.primary_unit(), "direct tools": registry.direct_tools,
        "servers": registry.spaces(), "unlisted servers": registry.unlisted_spaces,
        "units of rooms": registry.units(),
    }


#: Everything of a room or a server that is read outside the registry (a test holds it to that).
#: Whom it lists comes from the same statements on both sides, so it says that they arrive.
SETTINGS = (
    "platform", "ids", "primary_id", "persons", "unit", "label", "tools", "location", "ambient",
    "absorbed", "home_room", "proactive", "description", "voice", "guild", "discovered",
    "channel_name",
)


def _called(address: ResourceAddress) -> str:
    return f"{address.kind.value} {address.key}"
