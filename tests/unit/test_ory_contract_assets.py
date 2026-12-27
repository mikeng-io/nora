"""The managed-mode contract assets under `deploy/ory/`, pinned at self-hosted Ory v26.2.0.

Proven: declared content — the valid credentialless identity schema, generated-instance outcomes,
the OPL source model and v26.2.0 development config keys. Not proven: OPL compile/runtime behaviour;
`scripts.check_ory_policy` owns effective permission checks. Instances are generated, never copied.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ORY = ROOT / "deploy" / "ory"
SCHEMA_PATH = ORY / "kratos" / "identity.schema.json"
OPL_PATH = ORY / "keto" / "namespaces.ts"
KETO_CFG_PATH = ORY / "keto" / "keto.dev.yaml"
KRATOS_CFG_PATH = ORY / "kratos" / "kratos.dev.yaml"

SCHEMA = json.loads(SCHEMA_PATH.read_text())
OPL = OPL_PATH.read_text()
KETO_CFG = yaml.safe_load(KETO_CFG_PATH.read_text())
KRATOS_CFG = yaml.safe_load(KRATOS_CFG_PATH.read_text())

VALIDATOR = jsonschema.Draft7Validator(SCHEMA)


def test_identity_schema_is_a_valid_draft7_schema():
    jsonschema.Draft7Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "http://json-schema.org/draft-07/schema#"


def test_identity_schema_has_the_kratos_shape():
    """Kratos requires the identity schema to be a JSON Schema object whose
    `properties.traits` is itself a typed object — the shape the pinned
    meta-schema enforces."""
    assert SCHEMA["$id"].startswith("https://")
    assert SCHEMA["type"] == "object"
    traits = SCHEMA["properties"]["traits"]
    assert traits["type"] == "object"
    assert traits["properties"], "traits declares at least one property"
    assert traits["additionalProperties"] is False
    assert SCHEMA["additionalProperties"] is False


def test_identity_schema_names_a_proof_but_no_identifier_and_no_ownership():
    """The only Ory extension is what a device shows beside a passkey or an app's code: no
    trait is a sign-in identifier, a verifiable or a recovery address, and no account/binding
    field can creep into mutable traits (bindings live in Nora's store, grants in Keto)."""
    def extensions(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k.startswith("ory.sh/"):
                    yield k, v
                else:
                    yield from extensions(v)
        elif isinstance(node, list):
            for v in node:
                yield from extensions(v)

    assert list(extensions(SCHEMA)) == [("ory.sh/kratos", {"credentials": {
        "passkey": {"display_name": True}, "totp": {"account_name": True}}})]
    trait_names = set(SCHEMA["properties"]["traits"]["properties"])
    forbidden = {
        "email", "password", "username", "phone", "credentials",
        "account", "accounts", "person_id", "owner", "kratos_id",
        "external_id", "verifiable_addresses", "recovery_addresses",
    }
    assert not (trait_names & forbidden), trait_names & forbidden


def test_generated_instances_validate_and_refuse():
    assert VALIDATOR.is_valid({"traits": {"display_name": "M"}})
    assert VALIDATOR.is_valid(
        {"traits": {"display_name": "M", "labels": {"main": "personal"}}})
    assert VALIDATOR.is_valid({}), "traits may be absent entirely"
    assert VALIDATOR.is_valid({"traits": {}})


def test_social_is_an_explicit_boolean_never_a_truthy_string():
    """The opt-out's shape: `false` is recorded, anything that merely
    LOOKS enabled is a malformed instance Kratos itself refuses."""
    assert VALIDATOR.is_valid({"traits": {"social": True}})
    assert VALIDATOR.is_valid({"traits": {"social": False}})
    for instance in (
        {"traits": {"social": "yes"}},
        {"traits": {"social": 1}},
        {"traits": {"social": None}},
    ):
        assert not VALIDATOR.is_valid(instance), instance


@pytest.mark.parametrize("instance", [
    {"traits": {"email": "x@example.invalid"}},
    {"traits": {"owner": "miles"}},
    {"traits": {"account": "signal:+10000000001"}},
    {"traits": {"display_name": "M"}, "kratos_id": "i-1"},
    {"traits": {"labels": {"a": 1}}},
])
def test_account_ownership_and_credentials_cannot_enter_traits(instance):
    assert not VALIDATOR.is_valid(instance)


def _opl_class_body(name: str) -> str:
    if re.search(rf"class {name} implements Namespace \{{\s*\}}", OPL):
        return ""
    match = re.search(
        rf"class {name} implements Namespace \{{(.*?)\n\}}", OPL, re.S)
    assert match, f"{name} is not declared in the OPL source"
    return match.group(1)


def _permits_of(name: str) -> set[str]:
    return set(re.findall(r"(\w+): \(ctx: Context\)", _opl_class_body(name)))


def test_opl_imports_the_official_type_library():
    assert 'import { Namespace, Context } from "@ory/keto-namespace-types"' in OPL


def test_opl_declares_the_five_namespaces():
    for name in ("Identity", "Instance", "Unit", "Space", "Room"):
        _opl_class_body(name)


def test_opl_scope_relations_are_declared_on_every_scope():
    shared = (
        "grant_speak", "deny_speak", "grant_view", "deny_view",
        "grant_manage_members", "deny_manage_members",
        "grant_manage_grants", "deny_manage_grants",
        "grant_delegate", "deny_delegate",
    )
    for scope in ("Instance", "Unit", "Space", "Room"):
        body = _opl_class_body(scope)
        for rel in shared:
            assert re.search(rf"{rel}: Identity\[\]", body), f"{scope}.{rel}"
        for retired in ("member", "admin", "restricted"):
            assert not re.search(rf"{retired}: Identity\[\]", body), f"{scope}.{retired}"
    assert not re.search(r"(grant|deny)_direct: Identity\[\]", _opl_class_body("Space"))
    assert re.search(r"grant_direct: Identity\[\]", _opl_class_body("Unit"))
    assert re.search(r"deny_direct: Identity\[\]", _opl_class_body("Unit"))
    assert re.search(r"deny_direct: Identity\[\]", _opl_class_body("Instance"))
    assert not re.search(r"grant_direct: Identity\[\]", _opl_class_body("Instance"))
    assert not re.search(r"(grant|deny)_direct: Identity\[\]", _opl_class_body("Room"))


def test_opl_containment_edges_are_the_topology_direction():
    """Room -> unit|space, Space -> unit, Unit -> instance, and never the reverse:
    the only cross-scope relations are the parents Nora validates."""
    assert "unit: Unit[]" in _opl_class_body("Room")
    assert "space: Space[]" in _opl_class_body("Room")
    assert "unit: Unit[]" in _opl_class_body("Space")
    assert "instance: Instance[]" in _opl_class_body("Unit")
    assert "Room[]" not in _opl_class_body("Space")
    assert "Instance[]" not in _opl_class_body("Space")
    assert "Unit[]" not in _opl_class_body("Instance")
    assert "Space[]" not in _opl_class_body("Instance")
    assert "Room[]" not in _opl_class_body("Unit")
    assert "Space[]" not in _opl_class_body("Unit")
    assert "Room[]" not in _opl_class_body("Instance")


def test_opl_permit_inventory_matches_the_declared_model():
    """Every declared permit exists with the scope the design assigns it —
    the five tree permits on every scope, `direct` on `Unit` only and the instance's own two,
    each with its matching `blocked_` evaluator."""
    permits = {"speak", "view", "manage_members", "manage_grants", "delegate"}
    for scope in ("Room", "Space"):
        assert _permits_of(scope) == permits | {f"blocked_{p}" for p in permits}
    own = permits | {"manage_settings", "manage_credentials"}
    assert _permits_of("Instance") == own | {f"blocked_{p}" for p in own}
    unit_permits = permits | {"direct"}
    assert _permits_of("Unit") == unit_permits | {f"blocked_{p}" for p in unit_permits}
    assert _permits_of("Identity") == set()


def test_opl_deny_relations_are_per_permit_and_distinct_from_grants():
    for scope in ("Instance", "Unit", "Space", "Room"):
        body = _opl_class_body(scope)
        for permit in ("speak", "view", "manage_members", "manage_grants", "delegate"):
            assert f"!this.permits.blocked_{permit}(ctx)" in body
            assert f"this.related.deny_{permit}.includes(ctx.subject)" in body
            assert f"this.related.grant_{permit}.includes(ctx.subject)" in body
            assert not re.search(rf"^    {permit}: Identity\[\]", body, re.M)
    unit_body = _opl_class_body("Unit")
    assert "!this.permits.blocked_direct(ctx)" in unit_body
    assert "this.related.deny_direct.includes(ctx.subject)" in unit_body
    assert "this.related.grant_direct.includes(ctx.subject)" in unit_body
    assert not re.search(r"^    direct: Identity\[\]", unit_body, re.M)


def test_opl_inheritance_flows_downward_through_containment():
    """An instance permit reaches contained units, spaces and transitively rooms;
    deny inherits the same way. Nothing grants upward."""
    assert "instance.traverse((i) => i.permits.manage_members(ctx))" in \
        _opl_class_body("Unit")
    assert "unit.traverse((u) => u.permits.manage_members(ctx))" in \
        _opl_class_body("Space")
    assert "unit.traverse((u) => u.permits.blocked_speak(ctx))" in \
        _opl_class_body("Space")
    assert "unit.traverse((u) => u.permits.manage_members(ctx))" in \
        _opl_class_body("Room")
    assert "space.traverse((s) => s.permits.manage_members(ctx))" in \
        _opl_class_body("Room")
    assert "unit.traverse((u) => u.permits.blocked_speak(ctx))" in \
        _opl_class_body("Room")
    assert "space.traverse((s) => s.permits.blocked_speak(ctx))" in \
        _opl_class_body("Room")
    assert "instance.traverse((i) => i.permits.blocked_speak(ctx))" in \
        _opl_class_body("Unit")
    assert "instance.traverse((i) => i.related.deny_direct.includes(ctx.subject))" in \
        _opl_class_body("Unit")
    assert "traverse" not in _opl_class_body("Instance")


def test_opl_keeps_the_denies_of_the_level_before_and_nothing_it_allowed():
    """Until the first publish replaces its entries, a deny on a workspace still shuts out."""
    before = _opl_class_body("Workspace")
    assert re.findall(r"(\w+): Identity\[\]", before) == [
        f"deny_{action}" for action in
        ("speak", "view", "manage_members", "manage_grants", "delegate", "direct")]
    assert "permits" not in before
    uses = re.findall(r"workspace\.traverse\((.*)\)[,\s]", _opl_class_body("Unit"))
    assert len(uses) == 6
    assert all(".related.deny_" in use for use in uses)


def test_opl_has_no_legacy_role_relations():
    """The old role relations (`member`, `admin`, `restricted`) are gone from every namespace."""
    for scope in ("Instance", "Unit", "Space", "Room"):
        body = _opl_class_body(scope)
        for retired in ("member.includes", "admin.includes", "restricted.includes"):
            assert retired not in body, f"{scope}: {retired}"


def test_keto_dev_config_pins_the_v26_keys():
    assert KETO_CFG["namespaces"]["location"].startswith("file://")
    assert KETO_CFG["namespaces"]["experimental_strict_mode"] is True
    assert KETO_CFG["limit"]["max_read_depth"] == 16
    assert KETO_CFG["limit"]["max_batch_check_size"] == 256
    assert KETO_CFG["dsn"].startswith("sqlite://")
    assert KETO_CFG["serve"]["read"]["host"] == "127.0.0.1"
    assert KETO_CFG["serve"]["write"]["host"] == "127.0.0.1"


def test_kratos_identity_schema_names_are_exact():
    import inspect

    from nora.infra.ory.kratos import KratosClient

    schemas = KRATOS_CFG["identity"]["schemas"]
    assert KRATOS_CFG["identity"]["default_schema_id"] == "nora_identity"
    assert schemas[0]["id"] == "nora_identity"
    assert schemas[0]["url"] == "file:///etc/kratos/identity.schema.json"
    assert SCHEMA["$id"].endswith("/identity.schema.json")
    assert SCHEMA["title"] == "Nora identity"
    assert (inspect.signature(KratosClient).parameters["schema_id"].default
            == "nora_identity")


def test_kratos_dev_config_binds_the_committed_schema():
    schemas = KRATOS_CFG["identity"]["schemas"]
    assert KRATOS_CFG["identity"]["default_schema_id"] == schemas[0]["id"]
    assert schemas[0]["url"].endswith(SCHEMA_PATH.name)
    assert KRATOS_CFG["dsn"].startswith("sqlite://")
    assert KRATOS_CFG["serve"]["admin"]["host"] == "127.0.0.1"
    assert KRATOS_CFG["session"]["lifespan"] == "720h"
    assert KRATOS_CFG["feature_flags"]["use_continue_with_transitions"] is True
    methods = KRATOS_CFG["selfservice"]["methods"]
    assert methods["code"]["enabled"] is True
    assert methods["password"]["enabled"] is False
    assert methods["link"]["enabled"] is False
    flows = KRATOS_CFG["selfservice"]["flows"]
    assert flows["registration"]["enabled"] is False
    assert flows["verification"]["enabled"] is False
    assert flows["recovery"]["enabled"] is True
    assert flows["recovery"]["use"] == "code"
    assert flows["recovery"]["ui_url"]


def test_domain_permit_vocabulary_matches_the_opl_model():
    """`nora.domain.access_contract`'s `Action` set matches the OPL source —
    the typed contract and the permission model cannot drift apart."""
    from nora.domain.access_contract import Action

    declared = (
        _permits_of("Room")
        | _permits_of("Space")
        | _permits_of("Unit")
        | _permits_of("Instance")
    )
    declared = {p for p in declared if not p.startswith("blocked_")}
    assert declared == {a.value for a in Action}
    tree_declared = (
        _permits_of("Room") | _permits_of("Space") | _permits_of("Instance")
    )
    tree_declared = {p for p in tree_declared if not p.startswith("blocked_")}
    assert tree_declared == {a.value for a in Action if a is not Action.DIRECT}
