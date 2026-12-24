"""The way from the portal's origin to the issuer: what is passed on, what is closed, and what the
issuer never sees. The issuer and the door are stand-ins that tell what arrived."""

from __future__ import annotations

import json
import threading

import pytest

from tests.infra.test_portal_files_server import PAGE, RECIPE, Door, released, serving


@pytest.fixture(scope="module")
def portal(tmp_path_factory):
    issuer = Door()
    threading.Thread(target=issuer.serve_forever, daemon=True).start()
    try:
        with serving(tmp_path_factory.mktemp("portal"), issuer=issuer.server_port) as server:
            yield server
    finally:
        issuer.shutdown()
        issuer.server_close()


def _asked(portal, path: str, **headers: str) -> tuple[str, dict[str, str]]:
    """The address as it arrived, and the headers with it."""
    said = json.loads(portal.get(path, **headers).body)
    return said["path"], said["headers"]


@pytest.mark.parametrize("path", ["/oauth2/auth?client_id=example-game&state=a%2Fb",
                                  "/.well-known/openid-configuration", "/.well-known/jwks.json"])
def test_what_an_apps_sign_in_uses_reaches_the_issuer_on_the_portals_origin(portal, path):
    forged = {"X_Forwarded_For": "203.0.113.7", "Cf_Connecting_Ip": "203.0.113.7"}
    asked, given = _asked(portal, path, Host="portal.example", **forged)
    assert (asked, given["host"]) == (path, "portal.example")
    assert "203.0.113.7" not in json.dumps(given)


def test_a_code_is_exchanged_at_the_issuer(portal):
    connection = portal.connect()
    connection.request("POST", "/oauth2/token", body="grant_type=authorization_code&code=c")
    assert json.loads(connection.getresponse().read()) == {
        "body": "grant_type=authorization_code&code=c"}
    connection.close()


def test_the_door_keeps_its_own_addresses(portal):
    # Either stand-in answers alike, so the issuer is taken away to tell them apart.
    portal.docker("stop", "-t", "1", f"{portal.container}-issuer")
    try:
        assert portal.get("/.well-known/oauth-protected-resource").status == 200
        assert portal.get("/v1/system/health").status == 200
        away = portal.get("/oauth2/auth?client_id=example-game")
        assert away.status == 502 and PAGE not in away.body
    finally:
        portal.docker("start", f"{portal.container}-issuer")


@pytest.mark.parametrize("cookie", [
    "__Host-nora_session=made-up; ory_hydra_login_csrf=c",
    "ory_hydra_login_csrf=c; __Host-nora_session=made-up",
    "a=b; __Host-nora_session=made-up; ory_hydra_login_csrf=c",
])
def test_the_issuer_is_never_given_somebodys_session_and_keeps_its_own_cookies(portal, cookie):
    given = _asked(portal, "/oauth2/auth", Cookie=cookie)[1]["cookie"]
    assert "made-up" not in given and "ory_hydra_login_csrf=c" in given
    assert _asked(portal, "/v1/system/health", Cookie=cookie)[1]["cookie"] == cookie


@pytest.mark.parametrize("path", ["/oauth2/register", "/oauth2/device/auth", "/oauth2", "/oauth2/",
                                  "/oauth2/sessions/logout", "/oauth2/auth/requests/consent",
                                  "/oauth2/revoke", "//oauth2/register", "/OAUTH2/register",
                                  # Another address to the issuer than to the file server.
                                  "/oauth2/register/..%2ftoken", "/oauth2/%74oken?code=c",
                                  "/.well-known/x%2F..%2Fjwks.json"])
def test_the_rest_of_the_issuer_is_closed(portal, path):
    answer = portal.get(path)
    assert (answer.status, answer.body) == (404, "")


@pytest.mark.parametrize("path", ["/admin/clients", "/health/ready", "/userinfo"])
def test_an_address_of_the_issuers_outside_oauth_is_a_page_of_the_app(portal, path):
    assert portal.get(path).body == PAGE


def test_the_file_server_reaches_the_issuers_public_port_alone():
    way = released("x-nora-portal-issuer")["services"]
    relay = way["portal-issuer"]
    assert released()["services"]["portal"]["networks"] == ["portal"]
    assert set(way["portal"]) == {"environment"}  # it joins no network by this
    assert relay["networks"] == ["portal", "ory-issuer"] and "ports" not in relay
    assert [part.split(",")[0] for part in relay["command"]] == [
        "TCP-LISTEN:4444", "TCP:hydra:4444"]
    listen = dict(part.partition("=")[::2] for part in relay["command"][0].split(",")[1:])
    assert int(listen["max-children"]) + 50 < relay["pids_limit"]


def test_the_image_carries_the_way_to_the_issuer_where_the_release_names_it():
    [named] = released("x-nora-portal-issuer")["services"]["portal"]["environment"]
    name, _, route = named.partition("=")
    assert name == "NORA_ISSUER_ROUTES"
    folder, _, file = route.rpartition("/")
    [copied] = [line.split()[1:] for line in RECIPE.read_text().splitlines()
                if line.startswith("COPY deploy/portal/") and line.endswith(f" {folder}/")]
    assert copied == ["deploy/portal/Caddyfile", f"deploy/portal/{file}", f"{folder}/"]
    kept = RECIPE.with_name("Dockerfile.dockerignore").read_text().splitlines()
    assert f"!deploy/portal/{file}" in kept
