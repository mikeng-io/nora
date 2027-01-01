"""The way to the issuer, on the portal's origin and on a host of its own: what is passed on, what
is closed, and what the issuer never sees. The issuer and the door are stand-ins
that tell what arrived."""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from scripts.komodo_deploy import Issuer
from tests.infra.test_portal_files_server import (
    PAGE,
    RECIPE,
    Answer,
    Door,
    Portal,
    released,
    serving,
)

PORTAL, OWN = "portal.example", "auth.example"
TOGETHER = Issuer(f"https://{PORTAL}", f"https://{PORTAL}")
APART = Issuer(f"https://{OWN}", f"https://{PORTAL}", OWN)


@dataclass
class Shape:
    """The file server for one shape of the settings, asked at the issuer's host unless told."""

    server: Portal
    issuer: str
    stand_in: Door

    def get(self, path: str, **headers: str) -> Answer:
        return self.server.get(path, **{"Host": self.issuer, **headers})


@pytest.fixture(scope="module", params=[TOGETHER, APART], ids=["together", "apart"])
def portal(tmp_path_factory, request):
    issuer = Door()
    threading.Thread(target=issuer.serve_forever, daemon=True).start()
    try:
        with serving(tmp_path_factory.mktemp("portal"), issuer=issuer.server_port,
                     settings=request.param) as server:
            yield Shape(server, request.param.host or PORTAL, issuer)
    finally:
        issuer.shutdown()
        issuer.server_close()


def _asked(portal, path: str, **headers: str) -> tuple[str, dict[str, str]]:
    """The address as it arrived, and the headers with it."""
    said = json.loads(portal.get(path, **headers).body)
    return said["path"], said["headers"]


@pytest.mark.parametrize("path", ["/oauth2/auth?client_id=example-game&state=a%2Fb",
                                  "/oauth2/device/verify?user_code=a%2Fb//../c",
                                  "/.well-known/openid-configuration", "/.well-known/jwks.json",
                                  "/.well-known/oauth-authorization-server"])
def test_what_a_sign_in_uses_reaches_the_issuer_on_its_host(portal, path):
    forged = {"X_Forwarded_For": "203.0.113.7", "Cf_Connecting_Ip": "203.0.113.7",
              "X_Forwarded_Host": "203.0.113.7"}
    asked, given = _asked(portal, path, **forged)
    assert (asked, given["host"]) == (path, portal.issuer)
    assert "203.0.113.7" not in json.dumps(given)
    # A host is the same in capitals and with a port.
    assert _asked(portal, path, Host=f"{portal.issuer.upper()}:443")[0] == path


FORGED = {"X-Forwarded-For": "203.0.113.7", "Cf-Connecting-Ip": "203.0.113.7"}
COOKIES = "__Host-nora_session=made-up; ory_hydra_session=made-up"


def _sent(portal, method: str, path: str, body: str | None = None,
          **headers: str) -> tuple[int, dict[str, Any]]:
    """The status, and what arrived where anything did."""
    connection = portal.server.connect()
    connection.request(method, path, body=body, headers={
        "Host": portal.issuer, "Cookie": COOKIES, **FORGED, **headers})
    response = connection.getresponse()
    said = response.read().decode()
    connection.close()
    return response.status, json.loads(said) if response.status == 200 else {"body": said}


@pytest.mark.parametrize("path", ["/oauth2/token", "/oauth2/register", "/oauth2/device/auth"])
def test_what_a_client_sends_reaches_the_issuer_without_a_cookie_and_by_post_alone(portal, path):
    status, arrived = _sent(portal, "POST", path, "what it sends")
    assert (status, arrived["path"], arrived["body"]) == (200, path, "what it sends")
    assert "cookie" not in arrived["headers"] and "203.0.113.7" not in json.dumps(arrived)
    for method in ("GET", "PUT", "DELETE", "PATCH", "OPTIONS"):
        assert _sent(portal, method, path) == (404, {"body": ""}), method
    for written in (path.replace("t", "%74"), "/" + path, path.replace("/oauth2", "/oauth2/"),
                    path.replace("/oauth2", "/oauth2/."), path.replace("/oauth2", "/v1/../oauth2"),
                    path + "/"):
        assert _sent(portal, "POST", written, "what it sends") == (404, {"body": ""}), written


def test_a_client_cannot_send_the_issuer_more_than_a_registration_needs(portal):
    bearer = {"Authorization": "Bearer ory_at_a"}
    assert _sent(portal, "POST", "/oauth2/register", "x" * 60_000)[0] == 200
    assert _sent(portal, "POST", "/oauth2/register", "x" * 70_000)[0] == 413
    assert _sent(portal, "POST", "/oauth2/auth", "x" * 70_000)[0] == 413
    assert _sent(portal, "DELETE", f"/oauth2/register/{CLIENT}", "x" * 70_000, **bearer)[0] == 413


#: An id as the issuer makes them, the same in every test process.
CLIENT = str(uuid.uuid5(uuid.NAMESPACE_URL, "https://client.example"))


def test_a_client_ends_its_own_registration_with_its_token_in_the_header_alone(portal):
    own, bearer = f"/oauth2/register/{CLIENT}", {"Authorization": "Bearer ory_at_a.b-c_d"}
    status, arrived = _sent(portal, "DELETE", own, **bearer)
    assert (status, arrived["path"]) == (200, own)
    assert arrived["headers"]["authorization"] == bearer["Authorization"]
    assert "cookie" not in arrived["headers"] and "203.0.113.7" not in json.dumps(arrived)
    for path, headers in (
            (own, {}), (f"{own}?access_token=ory_at_a", {}), (own, {"Authorization": "Bearer "}),
            (own, {"Authorization": "Basic b3J5OmF0"}), (f"{own}?access_token=ory_at_a", bearer),
            (f"{own}/", bearer), (f"{own}/x", bearer), (f"/oauth2/register//{CLIENT}", bearer),
            (f"/oauth2//register/{CLIENT}", bearer), ("/oauth2/register/", bearer),
            ("/oauth2/register/..", bearer), ("/oauth2/register/../revoke", bearer),
            (f"/oauth2/revoke/../register/{CLIENT}", bearer),
            ("/oauth2/register/%2e%2e/revoke", bearer), (f"/oauth2/register/x%2f{CLIENT}", bearer),
            (f"/oauth2/%72egister/{CLIENT}", bearer)):
        assert _sent(portal, "DELETE", path, **headers) == (404, {"body": ""}), (path, headers)


@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "POST", "PATCH", "OPTIONS"])
def test_a_client_can_neither_read_nor_change_what_it_registered(portal, method):
    assert _sent(portal, method, f"/oauth2/register/{CLIENT}", "what it sends",
                 Authorization="Bearer ory_at_a") == (404, {"body": ""})


@pytest.mark.parametrize(("path", "methods"), [
    ("/oauth2/auth", "HEAD PUT DELETE PATCH OPTIONS"),
    ("/oauth2/device/verify", "HEAD POST PUT DELETE PATCH OPTIONS"),
    *((f"/.well-known/{name}", "POST PUT DELETE PATCH OPTIONS") for name in (
        "openid-configuration", "oauth-authorization-server", "jwks.json"))])
def test_what_is_only_read_or_opened_in_a_browser_takes_no_other_method(portal, path, methods):
    for method in methods.split():
        assert _sent(portal, method, path, "what it sends") == (404, {"body": ""}), method


def test_a_sign_in_may_be_asked_for_by_a_form(portal):
    status, arrived = _sent(portal, "POST", "/oauth2/auth", "client_id=a", Cookie="a=b; " + COOKIES)
    assert (status, arrived["body"]) == (200, "client_id=a")
    assert "nora_session" not in arrived["headers"]["cookie"]


def test_an_app_asks_whether_somebody_is_in_with_its_token_and_nothing_else(portal):
    asked, given = _asked(portal, "/userinfo?access_token=other", Authorization="Bearer ory_at_a",
                          Cookie="__Host-nora_session=made-up; ory_hydra_session=s")
    assert (asked, given["authorization"], "cookie" in given) == (
        "/userinfo", "Bearer ory_at_a", False)
    for method, path, headers, status in (
            ("POST", "/userinfo", {"Authorization": "bearer ory_at_a"}, 200),
            ("GET", "/userinfo", {}, 404),
            ("GET", "/userinfo?access_token=ory_at_a", {}, 404),
            ("POST", "/userinfo", {}, 404),
            ("GET", "/userinfo", {"Authorization": "Basic b3J5OmF0"}, 404),
            ("GET", "/userinfo", {"Authorization": "Bearer "}, 404),
            ("GET", "/userinfo", {"Cookie": "ory_hydra_session=s"}, 404),
            ("PUT", "/userinfo", {"Authorization": "Bearer ory_at_a"}, 404),
            ("GET", "/%75serinfo", {"Authorization": "Bearer ory_at_a"}, 404),
            ("GET", "/userinfo/", {"Authorization": "Bearer ory_at_a"}, 404),
            ("GET", "/userinfo/../oauth2/register", {"Authorization": "Bearer ory_at_a"}, 404)):
        connection = portal.server.connect()
        connection.request(method, path, body="access_token=ory_at_a" if method != "GET" else None,
                           headers={"Host": portal.issuer, **headers})
        assert connection.getresponse().status == status, (method, path, headers)
        connection.close()


def test_a_refusal_is_passed_on_only_from_an_issuer_that_can_tell(portal):
    def still_in() -> int:
        return portal.get("/userinfo", Authorization="Bearer ory_at_a").status

    refuses = portal.stand_in.refuses
    try:
        refuses.add("/userinfo")
        assert still_in() == 401
        refuses.add("/health/ready")  # as while it has lost its database
        assert still_in() == 503
    finally:
        refuses.clear()
    portal.server.docker("stop", "-t", "1", f"{portal.server.container}-issuer")
    try:
        assert still_in() == 502
    finally:
        portal.server.docker("start", f"{portal.server.container}-issuer")


def test_the_door_keeps_its_own_addresses(portal):
    # Either stand-in answers alike, so the issuer is taken away to tell them apart.
    server = portal.server
    server.docker("stop", "-t", "1", f"{server.container}-issuer")
    try:
        for host in (PORTAL, "unknown.example"):
            assert portal.get("/.well-known/oauth-protected-resource", Host=host).status == 200
            assert portal.get("/v1/system/health", Host=host).status == 200
        for path in ("/oauth2/auth?client_id=example-game", "/.well-known/openid-configuration",
                     "/.well-known/oauth-authorization-server", "/.well-known/jwks.json"):
            away = portal.get(path)
            assert away.status == 502 and PAGE not in away.body
    finally:
        server.docker("start", f"{server.container}-issuer")


@pytest.mark.parametrize("path", ["/oauth2/auth?client_id=example-game", "/oauth2/token",
                                  "/.well-known/openid-configuration", "/.well-known/jwks.json",
                                  "/.well-known/oauth-authorization-server",
                                  "/oauth2/%61uth", "/oauth2/register", "/oauth2/device/verify",
                                  f"/oauth2/register/{CLIENT}", "/userinfo"])
@pytest.mark.parametrize("host", [PORTAL, "unknown.example", f"{PORTAL}.{OWN}", f"x.{OWN}"])
def test_no_other_host_has_anything_of_an_issuer_on_a_host_of_its_own(portal, host, path):
    if portal.issuer == PORTAL:  # with the portal it has no host, and any is answered alike
        assert portal.get(path, Host=host).status == portal.get(path).status
        return
    # Who says for whom it was asked is not believed.
    answer = portal.get(path, Host=host, X_Forwarded_Host=OWN, Forwarded=f"host={OWN}",
                        Authorization="Bearer ory_at_made-up")
    assert (answer.status, answer.body) == (404, "")


@pytest.mark.parametrize("path", ["/", "/index.html", "/worker.js", "/assets/index-1a2b3c4d.js",
                                  "/sign-in/issuer/login?login_challenge=c", "/v1",
                                  "/v1/system/health", "/.well-known/oauth-protected-resource",
                                  "/.well-known/", "/admin/clients", "/health/ready",
                                  "/v1/%2e%2e/"])
def test_a_host_of_the_issuers_own_has_no_page_and_nothing_of_the_api(portal, path):
    if portal.issuer == PORTAL:
        assert portal.get(path).status == 200
        return
    answer = portal.get(path, X_Forwarded_Host=PORTAL)
    assert (answer.status, answer.body) == (404, "")


@pytest.mark.parametrize("host", [PORTAL, "unknown.example"])
def test_the_portal_and_an_unknown_host_have_the_app(portal, host):
    assert portal.get("/sign-in/issuer/login?login_challenge=c", Host=host).body == PAGE
    assert portal.get("/admin/clients", Host=host).body == PAGE


@pytest.mark.parametrize("cookie", [
    "__Host-nora_session=made-up; ory_hydra_login_csrf=c",
    "ory_hydra_login_csrf=c; __Host-nora_session=made-up",
    "a=b; __Host-nora_session=made-up; ory_hydra_login_csrf=c",
])
def test_the_issuer_is_never_given_somebodys_session_and_keeps_its_own_cookies(portal, cookie):
    for path in ("/oauth2/auth", "/oauth2/device/verify"):
        given = _asked(portal, path, Cookie=cookie)[1]["cookie"]
        assert "made-up" not in given and "ory_hydra_login_csrf=c" in given
    for path in ("/.well-known/openid-configuration", "/.well-known/oauth-authorization-server",
                 "/.well-known/jwks.json"):
        assert "cookie" not in _asked(portal, path, Cookie=cookie)[1]
    door = _asked(portal, "/v1/system/health", Host=PORTAL, Cookie=cookie)[1]
    assert door["cookie"] == cookie


@pytest.mark.parametrize("path", ["/oauth2/register", "/oauth2/device/auth", "/oauth2", "/oauth2/",
                                  "/oauth2/sessions/logout", "/oauth2/auth/requests/consent",
                                  "/oauth2/revoke", "//oauth2/register", "/OAUTH2/register",
                                  "/oauth2/fallbacks/login", "/oauth2/introspect", "/oauth2/device",
                                  "/oauth2/device/verify/", "//oauth2/auth", "/oauth2/./auth",
                                  "/oauth2/revoke/../auth", "/.well-known/./jwks.json",
                                  "/oauth2/device/%76erify", "/oauth2/device%2fverify",
                                  "/.well-known/oauth-authorization%2Dserver",
                                  # Another address to the issuer than to the file server.
                                  "/oauth2/register/..%2ftoken", "/oauth2/%74oken?code=c",
                                  "/.well-known/x%2F..%2Fjwks.json"])
def test_the_rest_of_the_issuer_is_closed(portal, path):
    answer = portal.get(path)
    assert (answer.status, answer.body) == (404, "")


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
    assert released("x-nora-portal-issuer")["services"]["portal"][
        "environment"] == TOGETHER.routes()  # what a wrapper that knows one shape alone adds
    named = [settings.routes()[0].partition("=")[2] for settings in (TOGETHER, APART)]
    [folder], files = {route.rpartition("/")[0] for route in named}, [
        f"deploy/portal/{route.rpartition('/')[2]}" for route in named]
    [copied] = [line.split()[2:] for line in RECIPE.read_text().splitlines()
                if line.startswith("COPY --chmod=644 deploy/portal/")
                and line.endswith(f" {folder}/")]
    assert copied == ["deploy/portal/Caddyfile", *files, f"{folder}/"]
    kept = RECIPE.with_name("Dockerfile.dockerignore").read_text().splitlines()
    assert {f"!{file}" for file in files} <= set(kept)
