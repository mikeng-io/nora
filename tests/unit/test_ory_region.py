"""`[identity.managed] region`: what it refuses beside it, in words that repeat no address."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from nora.config import ConfigError, load
from nora.config_identity import ManagedOryConfig

REGION = "ap-southeast-1"
GATEWAY = f"https://a1b2c3.execute-api.{REGION}.amazonaws.com"
WHOLE = {"region": REGION, "kratos_admin_url": f"{GATEWAY}/kratos-admin",
         "kratos_public_url": f"{GATEWAY}/kratos-public", "keto_read_url": f"{GATEWAY}/keto-read",
         "keto_write_url": f"{GATEWAY}/keto-write", "hydra_admin_url": f"{GATEWAY}/hydra-admin"}


def test_the_gateways_own_addresses_are_taken():
    assert ManagedOryConfig(**WHOLE).region == REGION
    assert ManagedOryConfig().region == ""


@pytest.mark.parametrize("key", ["kratos_admin_key_env", "keto_key_env"])
def test_a_region_beside_a_key_is_refused(key):
    with pytest.raises(ValidationError, match=f"region and {key}"):
        ManagedOryConfig(**WHOLE, **{key: "ORY_KEY"})


@pytest.mark.parametrize("name", [name for name in WHOLE if name != "region"])
def test_an_address_that_is_not_https_is_refused(name):
    with pytest.raises(ValidationError, match=f"{name} must be https"):
        ManagedOryConfig(**{**WHOLE, name: WHOLE[name].replace("https:", "http:")})


@pytest.mark.parametrize("name", [name for name in WHOLE if name != "region"])
@pytest.mark.parametrize("address", [
    "https://kratos.example/kratos-admin",
    GATEWAY.replace(REGION, "us-east-1"),
    f"{GATEWAY}.elsewhere.example/kratos-admin",
    f"https://elsewhere.example/{GATEWAY}",
    GATEWAY.replace("https://", "https://somebody:made-up-word@"),
    f"{GATEWAY}:8443/kratos-admin",
    f"{GATEWAY}/kratos-admin/",
    f"{GATEWAY}/kratos-admin?stage=1",
    f"{GATEWAY}/kratos-admin\n",
])
def test_an_address_that_is_not_the_regions_gateway_is_refused(name, address):
    with pytest.raises(ValidationError, match=f"{name} must be an API Gateway of region {REGION}"):
        ManagedOryConfig(**{**WHOLE, name: address})


def test_a_region_that_is_none_is_refused():
    with pytest.raises(ValidationError, match="region"):
        ManagedOryConfig(**{**WHOLE, "region": "elsewhere.example/"})


def test_a_refusal_does_not_repeat_the_address(example_config_path: Path):
    with example_config_path.open("a", encoding="utf-8") as config:
        config.write("\n[identity.managed]\n" + "".join(
            f'{name} = "{value}"\n' for name, value in {
                **WHOLE, "keto_write_url": f"{GATEWAY}/keto-write?key=made-up-word",
            }.items()))
    with pytest.raises(ConfigError, match="keto_write_url") as refused:
        load(example_config_path, require_secrets=False)
    assert "made-up-word" not in str(refused.value)
