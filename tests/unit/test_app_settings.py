"""`[api.apps]`: an entry that would tell an app more than who somebody is, or send a person or a
code where it must not go, is refused before anything starts."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from nora.app.composition_stores import managed_identity
from nora.app.startup import StartupError
from nora.config_api import ApiConfig
from nora.people import wire

PUBLIC = {"portal_origin": "https://nora.example", "url": "https://nora.example"}
APART = {**PUBLIC, "issuer_url": "https://auth.example"}
GAME = {"name": "Example Game", "url": "https://game.example/enter",
        "redirect_url": "https://game.example/enter/back"}


def _settings(apps: dict[str, Any], public: dict[str, str] = PUBLIC) -> ApiConfig:
    return ApiConfig.model_validate({"public": public, "apps": apps})


def test_an_app_is_one_entry_and_none_is_the_default() -> None:
    assert ApiConfig().named_apps() == ()
    [app] = _settings({"example-game": GAME}).named_apps()
    assert (app.client_id, app.name, app.url, app.redirect_url) == (
        "example-game", *GAME.values())
    assert app.stay == timedelta(hours=1)
    [longer] = _settings({"example-game": {**GAME, "stay_seconds": 43200}}).named_apps()
    assert longer.stay == timedelta(hours=12)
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
    {"stay_seconds": 86401},
    {"stay_seconds": 0},
])
def test_an_address_that_is_not_the_apps_own_page_over_https_is_refused(
    change: dict[str, Any],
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
    "https://nora.example/game/back", "https://NORA.example:8443/game/back",
    "https://auth.example/game/back", "https://AUTH.example:8443/game/back"])
@pytest.mark.parametrize("key", ["url", "redirect_url"])
def test_no_app_shares_the_portals_host_where_it_would_act_as_whoever_opens_it(
    key: str, address: str,
) -> None:
    with pytest.raises(ValidationError, match="portal's own host"):
        _settings({"example-game": {**GAME, key: address}}, APART)


@pytest.mark.parametrize("public", [
    {"portal_origin": "https://nora.example"},
    {**PUBLIC, "issuer_url": "http://auth.example"},
    # A browser gives the portal's cookie to every port of its host.
    {**PUBLIC, "issuer_url": "https://nora.example:8443"},
    # Nora's own URL is her API's, which the issuer's host does not answer for.
    {"portal_origin": "https://portal.example", "url": "https://nora.example"},
    {"portal_origin": "http://nora.example", "url": "http://nora.example"},
])
def test_an_app_needs_the_issuer_with_the_portal_or_on_a_host_of_its_own_over_https(
    public: dict[str, str],
) -> None:
    with pytest.raises(ValidationError, match=r"\[api.apps\] needs"):
        _settings({"example-game": GAME}, public)


@pytest.mark.parametrize("public", [
    PUBLIC, {**PUBLIC, "issuer_url": "https://nora.example/"},
    APART, {**PUBLIC, "issuer_url": "https://auth.example/"},
    {"portal_origin": "http://127.0.0.1:4455", "url": "http://127.0.0.1:4455"},
])
def test_the_issuer_may_be_with_the_portal_or_on_a_host_of_its_own(public: dict[str, str]) -> None:
    assert _settings({"example-game": GAME}, public).named_apps()


DISCORD = {"application_id": "100000000000000001", "public_key": "0A" * 32}


def test_an_app_may_name_the_discord_application_that_shows_it() -> None:
    assert _settings({"example-game": GAME}).named_apps()[0].discord is None
    [app] = _settings({"example-game": {**GAME, "discord": DISCORD}}).named_apps()
    assert app.discord is not None
    assert (app.discord.application_id, app.discord.public_key) == (
        "100000000000000001", b"\n" * 32)


@pytest.mark.parametrize("change", [
    {"application_id": ""}, {"application_id": "example"}, {"application_id": None},
    {"application_id": 100000000000000001}, {"public_key": ""}, {"public_key": "0a" * 31},
    {"public_key": "0g" * 32}, {"public_key": None},
    # Points of small order: the same made-up signature passes for any note.
    {"public_key": "00" * 32}, {"public_key": "01" + "00" * 31}, {"public_key": "00" * 31 + "80"},
    {"public_key": "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"},
    {"secret": "generated"}])
def test_a_discord_application_that_no_note_could_be_checked_by_is_refused(
    change: dict[str, Any],
) -> None:
    given = {name: value for name, value in {**DISCORD, **change}.items() if value is not None}
    with pytest.raises(ValidationError):
        _settings({"example-game": {**GAME, "discord": given}})


def test_two_apps_shown_by_one_discord_application_would_share_its_notes_so_they_are_refused(
) -> None:
    twin = {**GAME, "redirect_url": "https://twin.example/back", "discord": DISCORD}
    with pytest.raises(ValidationError, match="application_id of its own"):
        _settings({"example-game": {**GAME, "discord": DISCORD}, "example-twin": twin})
    assert _settings({"example-game": {**GAME, "discord": DISCORD}, "example-twin": {
        **twin, "discord": {**DISCORD, "application_id": "100000000000000002"}}})


async def test_the_nora_that_ends_what_apps_were_told_knows_each_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: dict[str, Any] = {}

    def services(**settings: Any) -> None:
        given.update(settings)
        raise ValueError("built no further")

    monkeypatch.setattr(wire, "managed_services", services)
    cfg = SimpleNamespace(
        api=_settings({"example-game": GAME}), credentials={},
        identity=SimpleNamespace(backend="managed", managed=SimpleNamespace(region=""),
                                 onboarding=SimpleNamespace(interval_seconds=300)))
    monkeypatch.setattr("nora.app.composition_stores.circle_observations", lambda _cfg: None)
    with pytest.raises(StartupError):
        await managed_identity(cfg, None, None, None)
    assert given["apps"] == ("example-game",)
