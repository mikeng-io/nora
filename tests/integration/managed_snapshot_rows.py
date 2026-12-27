"""Generated managed rows and revisions for whole-database snapshot checks."""

import uuid
from datetime import UTC, datetime, timedelta

_AT = datetime(2026, 9, 1, tzinfo=UTC)


def _id(kind: str, i: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"managed-snapshot:{kind}:{i}"))


ROWS = {
    "unit_place": lambda i: {
        "id": f"place:{i}", "unit": "u", "name": f"place {i}", "name_key": f"place {i}",
        "lat": 22.30, "lng": 114.20, "radius_m": 75.0, "saved_by": "a", "saved_at": _AT,
    },
    "resource_channel_observation": lambda i: {
        "guild_id": f"generated-guild-{i}", "channel_id": f"generated-channel-{i}",
        "name": f"Generated Channel {i}", "retired": False, "registered": True},
    "resource": lambda i: {
        "kind": "unit", "key": f"generated-resource-{i}", "operation_id": "generated-operation-0"},
    "unit": lambda i: {"key": f"generated-unit-{i}", "name": f"Generated Unit {i}"},
    "space": lambda i: {
        "key": f"discord/generated-server-{i}", "unit_key": "generated-unit-0",
        "platform": "discord", "native_id": f"generated-server-{i}"},
    "room": lambda i: {
        "key": f"signal/generated-room-{i}", "unit_key": "generated-unit-0", "platform": "signal",
        "label": f"Generated Room {i}", "location": False, "ambient": False},
    "platform_address": lambda i: {
        "platform": "discord", "native_id": f"generated-server-0/generated-channel-{i}",
        "use": "excluded", "space_key": "discord/generated-server-0"},
    "tool_permit": lambda i: {
        "resource_kind": "unit", "resource_key": "generated-resource-0",
        "audience": "private", "tool_server": f"generated-tool-{i}", "allowed": True,
        "operation_id": "generated-operation-0"},
    "managed_person": lambda i: {
        "person_id": f"generated-person-{i}", "display_name": f"Generated Identity {i}"},
    "managed_account": lambda i: {
        "account_id": _id("account", i), "person_id": "generated-person-0",
        "platform": "signal", "label": f"Generated Account {i}"},
    "managed_identifier": lambda i: {
        "platform": "signal", "kind": "uuid", "value": _id("identifier", i),
        "account_id": _id("account", 0)},
    "managed_alias": lambda i: {
        "former_person_id": f"generated-former-{i}", "person_id": "generated-person-0"},
    "managed_membership": lambda i: {
        "person_id": "generated-person-0", "scope_kind": "unit",
        "scope_id": f"generated-unit-{i}", "state": "member", "source": "generated"},
    "managed_membership_support": lambda i: {
        "person_id": "generated-person-0", "scope_kind": "unit",
        "scope_id": f"generated-unit-{i}", "source": "generated"},
    "managed_operation": lambda i: {
        "operation_id": f"generated-operation-{i}", "kind": "profile",
        "state": "pending", "detail": f"Generated pending {i}"},
    "managed_authority_block": lambda i: {
        "subject_id": f"generated-person-{i}" if i else None,
        "operation_id": "generated-operation-0"},
    "access_statement": lambda i: {
        "subject_id": f"generated-person-{i}" if i else None, "action": "view",
        "resource_kind": "group_room", "resource_key": "generated-room", "effect": "allow",
        "source": "authored", "operation_id": "generated-operation-0"},
    "managed_identity_hold": lambda i: {
        "person_id": "generated-person-0", "operation_id": f"generated-operation-{i}"},
    "managed_link_request": lambda i: {
        "request_id": f"generated-request-{i}", "snapshot": {"generated": i}},
    "managed_observation": lambda i: {
        "service": "generated-service", "collection": f"generated-collection-{i}",
        "scope_kind": "unit", "scope_id": "generated-unit", "observed_ms": i,
        "operation_id": "generated-operation-0", "effect": f"generated-effect-{i}"},
    "managed_scoped_name": lambda i: {
        "person_id": "generated-person-0", "scope_kind": "unit",
        "scope_id": f"generated-unit-{i}", "nickname": f"Generated Scoped {i}",
        "operation_id": "generated-operation-0"},
    "setting": lambda i: {
        "name": f"generated.setting_{i}", "text_value": f"Generated {i}",
        "operation_id": "generated-operation-0"},
}

REVISE = {
    "unit_place": ("name", lambda i: f"renamed place {i}"),
    "resource_channel_observation": ("name", lambda i: f"Generated Renamed Channel {i}"),
    "resource": ("state", lambda i: "retired"),
    "unit": ("name", lambda i: f"Generated Renamed Unit {i}"),
    "space": ("label", lambda i: f"Generated Relabelled Server {i}"),
    "room": ("label", lambda i: f"Generated Relabelled Room {i}"),
    "platform_address": ("name", lambda i: f"generated renamed channel {i}"),
    "tool_permit": ("allowed", lambda i: False),
    "managed_person": ("display_name", lambda i: f"Generated Renamed {i}"),
    "managed_account": ("label", lambda i: f"Generated Relabelled {i}"),
    "managed_identifier": ("created_at", lambda i: _AT + timedelta(seconds=i)),
    "managed_alias": ("created_at", lambda i: _AT + timedelta(seconds=i)),
    "managed_membership": ("state", lambda i: "left"),
    "managed_membership_support": ("created_at", lambda i: _AT + timedelta(seconds=i)),
    "managed_operation": ("detail", lambda i: f"Generated interrupted {i}"),
    "managed_authority_block": ("operation_id", lambda i: f"generated-operation-{i}-later"),
    "access_statement": ("operation_id", lambda i: f"generated-operation-{i}-later"),
    "managed_identity_hold": ("created_at", lambda i: _AT + timedelta(seconds=i)),
    "managed_link_request": ("snapshot", lambda i: {"generated": i, "revised": True}),
    "managed_observation": ("effect", lambda i: f"generated-revised-effect-{i}"),
    "managed_scoped_name": ("nickname", lambda i: f"Generated New Scoped {i}"),
    "setting": ("text_value", lambda i: f"Generated New {i}"),
}

APPEND = {
    "place_operation": lambda n: {
        "actor": "p", "id": _id("place-operation", n), "kind": "save_place",
        "subject": "place:0123456789ab", "digest": f"{n:064x}", "outcome": "complete",
        "revision": n},
    "notified_device_operation": lambda n: {
        "actor": "p", "id": _id("device-operation", n), "kind": "add_notified_device",
        "digest": f"{n:064x}", "device": _id("device", n), "outcome": "complete"},
    "managed_link_decision": lambda n: {
        "operation_id": f"generated-decision-{n}", "request_id": "generated-request-0",
        "effect_id": f"generated-effect-{n}", "evidence": {"generated": n}},
    # The first request has two sides; request4 exists before the third append.
    "managed_link_delivery": lambda n: {
        "request_id": f"generated-request-{4 if n == 3 else 0}",
        "side": "receiving" if n == 2 else "initiating", "nonce": f"generated-nonce-{n}"},
}
