"""The way to the issuer, on the portal's origin and on a host of its own: what is passed on, what
is closed, and what the issuer never sees. The issuer and the door are stand-ins
that tell what arrived."""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass

import pytest

from scripts.komodo_deploy import Issuer, app_frames
from tests.infra.test_portal_files_server import (
    PAGE,
    POLICY,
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
APPS = {"example-app": {"url": "https://app.example/enter",
                        "redirect_url": "https://app.example/enter/back"},
        "example-wiki": {"url": "https://wiki.example", "redirect_url": "https://wiki.example/b"}}


@dataclass
class Shape:
    """The file server for one shape of the settings, asked at the issuer's host unless told."""

    server: Portal
    issuer: str

    def get(self, path: str, **headers: str) -> Answer:
        return self.server.get(path, **{"Host": self.issuer, **headers})


def _frames(shape: Issuer) -> str:
    return app_frames({"api": {"apps": APPS, "public": {"issuer_url": shape.url}}})


@pytest.fixture(scope="module", params=[TOGETHER, APART], ids=["together", "apart"])
def portal(tmp_path_factory, request):
    issuer = Door()
    threading.Thread(target=issuer.serve_forever, daemon=True).start()
    try:
        with serving(tmp_path_factory.mktemp("portal"), issuer=issuer.server_port,
                     settings=request.param, frames=_frames(request.param)) as server:
            yield Shape(server, request.param.host or PORTAL)
    finally:
        issuer.shutdown()
        issuer.server_close()


def _asked(portal, path: str, **headers: str) -> tuple[str, dict[str, str]]:
    """The address as it arrived, and the headers with it."""
    said = json.loads(portal.get(path, **headers).body)
    return said["path"], said["headers"]


@pytest.mark.parametrize("path", ["/oauth2/auth?client_id=example-app&state=a%2Fb",
                                  "/.well-known/openid-configuration", "/.well-known/jwks.json"])
def test_what_an_apps_sign_in_uses_reaches_the_issuer_on_its_host(portal, path):
    forged = {"X_Forwarded_For": "203.0.113.7", "Cf_Connecting_Ip": "203.0.113.7",
              "X_Forwarded_Host": "203.0.113.7"}
    asked, given = _asked(portal, path, **forged)
    assert (asked, given["host"]) == (path, portal.issuer)
    assert "203.0.113.7" not in json.dumps(given)
    # A host is the same in capitals and with a port.
    assert _asked(portal, path, Host=f"{portal.issuer.upper()}:443")[0] == path


def test_a_code_is_exchanged_at_the_issuer(portal):
    connection = portal.server.connect()
    connection.request("POST", "/oauth2/token", body="grant_type=authorization_code&code=c",
                       headers={"Host": portal.issuer})
    assert json.loads(connection.getresponse().read()) == {
        "body": "grant_type=authorization_code&code=c"}
    connection.close()


def test_the_door_keeps_its_own_addresses(portal):
    # Either stand-in answers alike, so the issuer is taken away to tell them apart.
    server = portal.server
    server.docker("stop", "-t", "1", f"{server.container}-issuer")
    try:
        for host in (PORTAL, "unknown.example"):
            assert portal.get("/.well-known/oauth-protected-resource", Host=host).status == 200
            assert portal.get("/v1/system/health", Host=host).status == 200
        away = portal.get("/oauth2/auth?client_id=example-app")
        assert away.status == 502 and PAGE not in away.body
    finally:
        server.docker("start", f"{server.container}-issuer")


@pytest.mark.parametrize("path", ["/oauth2/auth?client_id=example-app", "/oauth2/token",
                                  "/.well-known/openid-configuration", "/.well-known/jwks.json",
                                  "/oauth2/%61uth", "/oauth2/register"])
@pytest.mark.parametrize("host", [PORTAL, "unknown.example", f"{PORTAL}.{OWN}", f"x.{OWN}"])
def test_no_other_host_has_anything_of_an_issuer_on_a_host_of_its_own(portal, host, path):
    if portal.issuer == PORTAL:  # with the portal it has no host, and any is answered alike
        assert portal.get(path, Host=host).status == portal.get(path).status
        return
    # Who says for whom it was asked is not believed.
    answer = portal.get(path, Host=host, X_Forwarded_Host=OWN, Forwarded=f"host={OWN}")
    assert (answer.status, answer.body) == (404, "")


@pytest.mark.parametrize("path", ["/", "/index.html", "/worker.js", "/assets/index-1a2b3c4d.js",
                                  "/sign-in/issuer/login?login_challenge=c", "/v1",
                                  "/v1/system/health", "/.well-known/oauth-protected-resource",
                                  "/.well-known/", "/admin/clients", "/userinfo", "/v1/%2e%2e/"])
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


def _framing(portal, path: str) -> tuple[str, str, str]:
    """What may stand in a frame on this page, who may frame it, and what an old browser is told."""
    [policy] = (answer := portal.get(path, Host=PORTAL)).headers.get_all("Content-Security-Policy")
    [frames] = re.findall(r"frame-src ([^;]+)", policy)
    [ancestors] = re.findall(r"frame-ancestors ([^;]+)$", policy)
    # Nothing else of the policy is any wider for an app.
    assert policy == POLICY.replace("frame-src 'none'", f"frame-src {frames}").replace(
        "frame-ancestors 'none'", f"frame-ancestors {ancestors}")
    [old] = answer.headers.get_all("X-Frame-Options")
    return frames, ancestors, old


@pytest.mark.parametrize("path", [
    "/sign-in/issuer/login", "/sign-in/issuer/login?login_challenge=%2F",
    "/sign-in/issuer/consent?consent_challenge=c"])
def test_only_the_portal_may_frame_the_two_pages_that_hand_somebody_on(portal, path):
    assert _framing(portal, path)[1:] == ("'self'", "SAMEORIGIN")


@pytest.mark.parametrize("path", [
    "/", "/index.html", "/apps/example-app", "/sign-in", "/you", "/worker.js",
    "/assets/index-1a2b3c4d.js", "/assets/gone-00000000.js", "/v1/breaks",
    "/sign-in/issuer/error", "/sign-in/issuer/code", "/sign-in/issuer/login/",
    "/sign-in/issuer/login/x", "/sign-in/issuer/loginx", "/sign-in/issuer/%6cogin",
    "//sign-in/issuer/login", "/x/sign-in/issuer/login", "/?/sign-in/issuer/login"])
def test_nobody_may_frame_any_other_page_and_each_frames_the_named_apps_alone(portal, path):
    issuer = "https://portal.example" if portal.issuer == PORTAL else "https://auth.example"
    assert _framing(portal, path) == (
        f"'self' {issuer} https://app.example https://wiki.example", "'none'", "DENY")


@pytest.mark.parametrize("cookie", [
    "__Host-nora_session=made-up; ory_hydra_login_csrf=c",
    "ory_hydra_login_csrf=c; __Host-nora_session=made-up",
    "a=b; __Host-nora_session=made-up; ory_hydra_login_csrf=c",
])
def test_the_issuer_is_never_given_somebodys_session_and_keeps_its_own_cookies(portal, cookie):
    given = _asked(portal, "/oauth2/auth", Cookie=cookie)[1]["cookie"]
    assert "made-up" not in given and "ory_hydra_login_csrf=c" in given
    door = _asked(portal, "/v1/system/health", Host=PORTAL, Cookie=cookie)[1]
    assert door["cookie"] == "__Host-nora_session=made-up"


@pytest.mark.parametrize("path", ["/oauth2/register", "/oauth2/device/auth", "/oauth2", "/oauth2/",
                                  "/oauth2/sessions/logout", "/oauth2/auth/requests/consent",
                                  "/oauth2/revoke", "//oauth2/register", "/OAUTH2/register",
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
    [copied] = [line.split()[1:] for line in RECIPE.read_text().splitlines()
                if line.startswith("COPY deploy/portal/") and line.endswith(f" {folder}/")]
    assert copied == ["deploy/portal/Caddyfile", *files, f"{folder}/"]
    kept = RECIPE.with_name("Dockerfile.dockerignore").read_text().splitlines()
    assert {f"!{file}" for file in files} <= set(kept)
