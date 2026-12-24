"""`[api.apps]`: an entry that would tell an app more than who somebody is, or send a person or a
code where it must not go, is refused before anything starts."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from nora.config_api import ApiConfig

PUBLIC = {"portal_origin": "https://nora.example", "url": "https://nora.example"}
GAME = {"name": "Example Game", "url": "https://game.example/enter",
        "redirect_url": "https://game.example/enter/back"}


def _settings(apps: dict[str, Any], public: dict[str, str] = PUBLIC) -> ApiConfig:
    return ApiConfig.model_validate({"public": public, "apps": apps})


def test_an_app_is_one_entry_and_none_is_the_default() -> None:
    assert ApiConfig().named_apps() == ()
    [app] = _settings({"example-game": GAME}).named_apps()
    assert (app.client_id, app.name, app.url, app.redirect_url) == (
        "example-game", *GAME.values())
    # On one machine an app may be tried without a certificate.
    here = {**GAME, "url": "http://127.0.0.1:3000/", "redirect_url": "http://127.0.0.1:3000/back"}
    assert _settings({"example-game": here}).named_apps()


@pytest.mark.parametrize("change", [
    {"redirect_url": "http://game.example/enter/back"},
    {"redirect_url": "https://who:secret@game.example/back"},
    {"redirect_url": "https://game.example/back#part"},
    {"redirect_url": "https://game.example\\@evil.example/"},
    {"url": "javascript:alert(1)"},
    {"url": "//game.example/"},
    {"name": "  "},
    {"scope": "openid profile"},
])
def test_an_address_that_is_not_the_apps_own_page_over_https_is_refused(
    change: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        _settings({"example-game": {**GAME, **change}})


def test_two_apps_on_one_host_would_be_told_the_same_number_so_they_are_refused() -> None:
    twin = {**GAME, "redirect_url": "https://GAME.example:443/other/back"}
    with pytest.raises(ValidationError, match="host of its own"):
        _settings({"example-game": GAME, "example-twin": twin})
    assert _settings({"example-game": GAME, "example-twin": {
        **GAME, "redirect_url": "https://twin.example/back"}})


@pytest.mark.parametrize("address", [
    "https://nora.example/game/back", "https://NORA.example:8443/game/back"])
@pytest.mark.parametrize("key", ["url", "redirect_url"])
def test_no_app_shares_the_portals_host_where_it_would_act_as_whoever_opens_it(
    key: str, address: str,
) -> None:
    with pytest.raises(ValidationError, match="portal's own host"):
        _settings({"example-game": {**GAME, key: address}})


@pytest.mark.parametrize("public", [
    {"portal_origin": "https://nora.example"},
    {**PUBLIC, "issuer_url": "https://issuer.example"},
    {"portal_origin": "https://portal.example", "url": "https://nora.example"},
])
def test_an_app_needs_the_issuer_where_the_pages_it_asks_through_are(
    public: dict[str, str],
) -> None:
    with pytest.raises(ValidationError, match=r"\[api.apps\] needs"):
        _settings({"example-game": GAME}, public)
    assert _settings({"example-game": GAME}, {**PUBLIC, "issuer_url": "https://nora.example/"})
