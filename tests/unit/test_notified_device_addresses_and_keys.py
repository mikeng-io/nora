"""Which address a browser may register, and the key pair and settings notices need."""

from __future__ import annotations

from typing import Any

import pytest

from nora.config_api import ApiConfig
from nora.conversation.domain.notified_devices import valid_address
from nora.infra.push_keys import load_private_key, new_key_pair


@pytest.mark.parametrize("address", [
    "https://push.example/send/abc", "https://push.example:443/x?y=z", "https://8.8.8.8/x"])
def test_an_https_address_outside_is_taken(address: str) -> None:
    assert valid_address(address)


@pytest.mark.parametrize("address", [
    "http://push.example/x", "https://push.example:8443/x", "https://user:pw@push.example/x",
    "https://push.example/x#part", "https://127.0.0.1/x", "https://10.0.0.8/x",
    "https://169.254.169.254/latest", "https://[::1]/x", "https://[fd00::1]/x",
    "https://localhost/x", "https:///x", "https://push.example/a b", "ftp://push.example/x",
    "https://push.example:port/x", "https://push.example/" + "x" * 2048, ""])
def test_any_other_address_is_refused(address: str) -> None:
    assert not valid_address(address)


def test_a_private_key_loads_only_with_its_own_public_key() -> None:
    public, private = new_key_pair()
    assert load_private_key(private, public=public) is not None
    for wrong in ("", "not a key", private[:-4], new_key_pair()[1]):
        with pytest.raises(ValueError, match="private key") as refused:
            load_private_key(wrong, public=public)
        assert private not in str(refused.value)


def _api(**changed: Any) -> dict[str, Any]:
    notifications = {"enabled": True, "public_key": new_key_pair()[0],
                     "private_key_env": "FIXTURE_KEY", **changed}
    return {"public": {"portal_origin": "https://portal.example"}, "notifications": notifications}


def test_notifications_are_off_unless_turned_on_whole() -> None:
    assert ApiConfig().notifications.enabled is False
    assert ApiConfig.model_validate(_api()).notifications.enabled is True
    for broken in (_api(public_key=""), _api(public_key="A" * 87), _api(private_key_env=""),
                   {**_api(), "public": {"portal_origin": "http://portal.example"}}):
        with pytest.raises(ValueError, match=r"\[api\.notifications\]"):
            ApiConfig.model_validate(broken)


def test_the_check_before_a_start_refuses_a_missing_or_foreign_key_and_a_start_does_not() -> None:
    public, private = new_key_pair()
    foreign = new_key_pair()[1]
    settings = ApiConfig.model_validate(_api(public_key=public))
    settings.check_secrets({"FIXTURE_KEY": private})
    for credentials in ({}, {"FIXTURE_KEY": foreign}):
        with pytest.raises(ValueError, match="FIXTURE_KEY") as refused:
            settings.check_secrets(credentials)
        assert foreign not in str(refused.value)
        settings.check_secrets(credentials, starting=True)
    ApiConfig().check_secrets({})
