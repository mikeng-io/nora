"""The managed-mode contract assets under `deploy/ory/`, pinned at self-hosted Ory v26.2.0.

Proven: declared content — the valid credentialless identity schema and generated-instance outcomes.
Instances are generated, never copied.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ORY = ROOT / "deploy" / "ory"
SCHEMA_PATH = ORY / "kratos" / "identity.schema.json"
KRATOS_CFG_PATH = ORY / "kratos" / "kratos.dev.yaml"

SCHEMA = json.loads(SCHEMA_PATH.read_text())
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
    field can creep into mutable traits (those are in Nora's own record)."""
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
