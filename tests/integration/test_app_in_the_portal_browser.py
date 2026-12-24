"""Integration: an app the settings name, inside the built portal, in a real Chromium. The portal,
the issuer and the app are three hosts of one site. The file server is the released one, the issuer
the pinned Hydra and the door Nora's own; the app is a plain OpenID Connect client."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
import shutil
import subprocess
from base64 import urlsafe_b64encode
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import aiohttp
import jwt
import pytest
from aiohttp import web

from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.installation_api import InstallationItem, NamedApp
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import App, PersonSession, SessionBinding
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.infra.computer.browser import BrowserError, CdpConnection
from nora.infra.ory import HydraClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AccountSessions, CodeSignIn
from nora.people.app.fresh_proof import FreshProof
from nora.people.app.proofs import OwnProofs
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeIdentityRegistry
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.session_opener import FakeSessionOpener
from nora.testing.sign_in_codes import FakeSignInCodes, every_platform_well
from nora.testing.statement_record import FakeStatementRecord
from scripts.ci_images import image_for_ci
from scripts.komodo_deploy import Issuer, app_frames
from tests.infra.test_portal_files_server import CONFIG, ISSUER_ROUTES, RECIPE
from tests.integration.managed_ory import _docker, hydra_service
from tests.integration.test_client_sign_in_ory import _free_port
from tests.integration.test_web_browse_journey import _chromium

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
PHONE = Identifier("signal", "phone", "+12015550111")
WAIT = 20


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The portal as a release builds it, from the code as it is now."""
    npm = shutil.which("npm")
    if npm is None:
        if os.environ.get("NORA_TEST_CHROME_REQUIRED"):
            pytest.fail("npm is required to build the portal")
        pytest.skip("npm is unavailable")
    folder = tmp_path_factory.mktemp("portal") / "dist"

    def run(*args: str) -> None:
        done = subprocess.run(  # noqa: S603 — fixed arguments
            [npm, *args], cwd=ROOT / "portal", capture_output=True, text=True, timeout=300,
            env={**os.environ, "VITE_NORA_DATA": "api"})
        assert done.returncode == 0, done.stderr[-4000:]

    if not (ROOT / "portal/node_modules").is_dir():
        run("ci")
    run("run", "build", "--", "--outDir", str(folder))
    for made in (folder.parent, folder, *folder.rglob("*")):
        made.chmod(0o755 if made.is_dir() else 0o644)  # the container's user is nobody here
    return folder


@dataclass
class Site:
    """What the browser meets, and what each side saw of it."""

    portal: str
    issuer: str
    apps: tuple[App, App]
    sessions: FakeSessionAuthority
    codes: FakeSignInCodes
    begun: list[str] = field(default_factory=list)  # each time the app sent somebody to sign in

    @property
    def page(self) -> str:
        return f"{self.portal}/apps/{self.apps[0].client_id}"


@contextlib.contextmanager
def _file_server(files: Path, port: int, door: int, hydra: str, told: list[str]) -> Iterator[None]:
    """The released file server, with the issuer's public port where a release has its relay."""
    name = f"nora-app-page-{uuid4().hex[:10]}"
    caddy = image_for_ci(re.findall(r"^FROM (\S+)$", RECIPE.read_text(), re.M)[-1])
    _docker("network", "create", name)
    try:
        _docker("network", "connect", "--alias", "portal-issuer", name, hydra)
        _docker("run", "-d", "--name", name, "--network", name, "--user", "65532:65532",
                "--add-host", "host.docker.internal:host-gateway", "-p", f"127.0.0.1:{port}:8080",
                "--tmpfs", "/data:uid=65532,gid=65532",
                "-e", f"NORA_PUBLIC_DOOR=host.docker.internal:{door}",
                *(part for one in told for part in ("-e", one)), "-v", f"{files}:/srv:ro",
                *(part for file in (CONFIG, *ISSUER_ROUTES)
                  for part in ("-v", f"{file}:/etc/caddy/{file.name}:ro")), caddy)
        yield
    finally:
        for command in (("rm", "-f", name), ("network", "disconnect", "-f", name, hydra),
                        ("network", "rm", name)):
            subprocess.run(["docker", *command], capture_output=True, timeout=60)  # noqa: S603


def _app(site: Site, http: aiohttp.ClientSession, issuer_inside: str) -> web.Application:
    """An app that lets in whoever the issuer names, and says who that is."""
    [app, _] = site.apps
    asked: dict[str, str] = {}

    async def enter(request: web.Request) -> web.Response:
        if name := request.cookies.get("app_name"):
            return web.Response(
                text=f"<title>in</title><p>Hello {name}</p>", content_type="text/html")
        state, proof = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        asked[state] = proof
        site.begun.append(state)
        challenge = urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).rstrip(b"=").decode()
        raise web.HTTPFound(f"{site.issuer}/oauth2/auth?" + urlencode({
            "client_id": app.client_id, "response_type": "code", "scope": "openid",
            "redirect_uri": app.redirect_url, "state": state, "nonce": state,
            "code_challenge": challenge, "code_challenge_method": "S256"}))

    async def back(request: web.Request) -> web.Response:
        async with http.post(f"{issuer_inside}/oauth2/token", data={
                "client_id": app.client_id, "grant_type": "authorization_code",
                "code": request.query["code"], "redirect_uri": app.redirect_url,
                "code_verifier": asked.pop(request.query["state"])}) as resp:
            got = await resp.json()
        who = jwt.decode(got["id_token"], options={"verify_signature": False})
        answer = web.HTTPFound(app.url)
        answer.set_cookie("app_name", who["name"], httponly=True, secure=True, samesite="Lax")
        raise answer

    served = web.Application()
    served.add_routes([web.get("/enter", enter), web.get("/enter/back", back)])
    return served


@asynccontextmanager
async def _site(built: Path) -> AsyncIterator[Site]:
    port, app_port, door_port = _free_port(), _free_port(), _free_port()
    portal, issuer = (f"http://{host}.nora.localhost:{port}" for host in ("portal", "auth"))
    own = f"http://app.nora.localhost:{app_port}"
    apps = (App("example-app", "Example App", f"{own}/enter", f"{own}/enter/back"),
            App("example-wiki", "Example Wiki", "http://wiki.nora.localhost:1/",
                "http://wiki.nora.localhost:1/back"))
    settings = {"api": {"public": {"portal_origin": portal, "url": portal, "issuer_url": issuer},
                        "apps": {app.client_id: {"url": app.url, "redirect_url": app.redirect_url}
                                 for app in apps}}}
    given = Issuer(issuer, portal, "auth.nora.localhost")
    bindings, registry = FakeBindingStore(), FakeIdentityRegistry()
    sessions = FakeSessionAuthority()
    binding = SessionBinding("person_alpha", "0", "acct_alpha", "0")
    await bindings.register(
        person=ManagedPerson(person_id="person_alpha", lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id="acct_alpha", person_id="person_alpha", platform="signal",
            identifiers=frozenset({PHONE}), state=AccountState.BOUND))
    await bindings.set_display_name(person_id="person_alpha", display_name="Alpha")
    await registry.ensure_identity(external_id="person_alpha", traits={"display_name": "Alpha"})
    sessions.admitted.add("person_alpha")
    codes = FakeSignInCodes({("signal", PHONE.value): (PHONE, binding)})
    site = Site(portal, issuer, apps, sessions, codes)
    installation = InstallationItem(
        id="installation", timezone="Asia/Hong_Kong", map_seconds=None, notification_key=None,
        uploads=None, apps=[NamedApp(id=a.client_id, name=a.name, url=a.url) for a in apps])
    with hydra_service(given.environment()) as hydra, _file_server(
            built, port, door_port, hydra.container,
            [*given.routes(), f"NORA_APP_FRAMES={app_frames(settings)}"]):
        _docker("exec", hydra.container, "hydra", "create", "oauth2-client",
                "--endpoint", "http://127.0.0.1:4445", "--id", apps[0].client_id,
                "--name", apps[0].name, "--redirect-uri", apps[0].redirect_url,
                "--grant-type", "authorization_code", "--response-type", "code",
                "--scope", "openid", "--subject-type", "pairwise",
                "--token-endpoint-auth-method", "none")
        async with aiohttp.ClientSession() as http:
            asked, statements = HydraClient(http, hydra.admin_url), FakeStatementRecord()
            door = build_public_door(
                routes=public_routes(bindings=bindings, sessions=sessions, issuer=asked,
                                     installation=installation),
                operations=public_operations(
                    bindings=bindings, sessions=sessions, issuer=asked,
                    statements=statements, fresh_proof_seconds=300),
                proofs=OwnProofs(
                    bindings=bindings, proofs=FakeProofAuthority(), statements=statements,
                    sessions=sessions, portal_origin=portal,
                    fresh_proof=FreshProof(
                        bindings=bindings, sessions=sessions, statements=statements,
                        window=timedelta(minutes=5), codes=True)),
                metrics=Metrics(), bindings=bindings, sessions=sessions, portal_origin=portal,
                sign_in=CodeSignIn(
                    codes=codes, opener=FakeSessionOpener(sessions, lifespan=timedelta(hours=1)),
                    account_sessions=AccountSessions(bindings, registry), max_in_flight=4,
                    platforms=("signal",), well=every_platform_well),
                issuer=asked, apps=apps, issuer_url=issuer, resource_url=portal,
                fresh_proof_seconds=300, statements=statements)
            runners = [await serve(door, door_port),
                       await serve(_app(site, http, hydra.public_url), app_port, host="127.0.0.1")]
            try:
                yield site
            finally:
                for runner in runners:
                    await runner.cleanup()


@dataclass
class Page:
    """One tab and what is in its frames, each asked in a world of its own beside its scripts."""

    cdp: CdpConnection
    session: str

    async def call(self, method: str, session: str | None = None, **params: Any) -> dict[str, Any]:
        return await self.cdp.call(method, params, session_id=session or self.session)

    async def where(self, at: str | None) -> tuple[str, int] | None:
        """The page itself, or the frame in it that is at this address."""
        tree = (await self.call("Page.getFrameTree"))["frameTree"]
        frames = [tree["frame"]] if at is None else [
            child["frame"] for child in tree.get("childFrames", ())]
        session = self.session
        if at is not None and not any(one["url"].startswith(at) for one in frames):
            # A browser that gives every origin a process of its own has the frame apart.
            for target in (await self.cdp.call("Target.getTargets"))["targetInfos"]:
                if target["type"] == "iframe" and target["url"].startswith(at):
                    session = (await self.cdp.call("Target.attachToTarget", {
                        "targetId": target["targetId"], "flatten": True}))["sessionId"]
                    frames = [(await self.call(
                        "Page.getFrameTree", session))["frameTree"]["frame"]]
        for one in frames:
            if at is None or one["url"].startswith(at):
                world = await self.call("Page.createIsolatedWorld", session, frameId=one["id"])
                return session, world["executionContextId"]
        return None

    async def refused(self) -> list[str]:
        """The addresses that a frame asked for and may not show. A Chromium may keep each such
        frame in a process of its own, or beside the page around it."""
        urls: set[str] = set()

        def look(tree: dict[str, Any]) -> None:
            urls.update(filter(None, [tree["frame"].get("unreachableUrl")]))
            for child in tree.get("childFrames", ()):
                look(child)

        look((await self.call("Page.getFrameTree"))["frameTree"])
        for target in (await self.cdp.call("Target.getTargets"))["targetInfos"]:
            if target["type"] != "iframe":
                continue
            with contextlib.suppress(BrowserError):  # one that has just gone
                session = (await self.cdp.call("Target.attachToTarget", {
                    "targetId": target["targetId"], "flatten": True}))["sessionId"]
                look((await self.cdp.call(
                    "Page.getFrameTree", session_id=session, wait_s=1))["frameTree"])
        return sorted(urls)

    async def js(self, code: str, at: str | None = None) -> Any:
        """What the code comes to, run as if somebody had just pressed something there."""
        found = await self.where(at)
        assert found is not None, f"nothing is at {at}"
        session, context = found
        said = await self.call("Runtime.evaluate", session, contextId=context, userGesture=True,
                               awaitPromise=True, returnByValue=True,
                               expression=f"(async () => {{ {code} }})()")
        assert "exceptionDetails" not in said, said
        return said["result"].get("value")

    async def until(self, code: str, at: str | None = None) -> None:
        for _ in range(WAIT * 10):
            # A page that is just being replaced has nobody to ask.
            with contextlib.suppress(AssertionError, BrowserError):
                if await self.js(f"return {code}", at):
                    return
            await asyncio.sleep(0.1)
        text = await self.js("return `${location.href} ${document.body.innerText}`")
        pytest.fail(f"never came to be: {code}\n{text}")

    async def size(self, width: int, height: int) -> None:
        await self.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                        deviceScaleFactor=1, mobile=False)

    async def go(self, url: str) -> None:
        await self.call("Page.navigate", url=url)

    async def clear(self) -> None:
        await self.call("Network.clearBrowserCookies")

    async def sign_in(self, site: Site) -> None:
        """By a code, on the portal's own page, as a person does."""
        await self.until("location.pathname === '/sign-in' && !!document.querySelector('#acct')")
        await self._type("#acct", PHONE.value)
        await self.until("!!document.querySelector('#code')")
        await self._type("#code", site.codes.sent[-1][1])

    async def _type(self, at: str, text: str) -> None:
        await self.js(f"document.querySelector('{at}').focus()")
        await self.call("Input.insertText", text=text)
        await self.js(f"document.querySelector('{at}')?.form.requestSubmit()")


@asynccontextmanager
async def _tab(tmp_path: Path) -> AsyncIterator[Page]:
    async with _chromium(tmp_path, names="*.nora.localhost") as endpoint, \
            aiohttp.ClientSession() as http, http.ws_connect(
                endpoint.replace("http", "ws", 1), max_msg_size=0) as ws:
        cdp = CdpConnection(ws)
        try:
            target = await cdp.call("Target.createTarget", {"url": "about:blank"})
            attached = await cdp.call("Target.attachToTarget", {
                "targetId": target["targetId"], "flatten": True})
            page = Page(cdp, attached["sessionId"])
            await page.call("Page.enable")
            await page.size(1280, 900)
            yield page
        finally:
            await cdp.close()


async def _signed_in(page: Page, site: Site) -> None:
    now = datetime.now(UTC)
    site.sessions.mint("generated-token", PersonSession(
        "generated-session", "person_alpha", now, now, now + timedelta(hours=1), active=True))
    await page.call("Network.setCookie", name=SESSION_COOKIE_NAME, value="generated-token",
                    url=site.portal, path="/", secure=True, httpOnly=True, sameSite="Strict")


HELLO = "document.body.innerText.trim() === 'Hello Alpha'"


async def test_the_app_knows_whoever_is_signed_in_and_whoever_is_not_signs_in_on_the_portal(
    built: Path, tmp_path: Path,
) -> None:
    async with _site(built) as site, _tab(tmp_path) as page:
        [app, wiki] = site.apps
        await _signed_in(page, site)
        await page.go(site.page)
        await page.until(HELLO, app.url)
        shown = await page.js("""return [location.href, document.title,
            document.querySelector('.main h1').textContent, document.activeElement.tagName,
            [...document.querySelectorAll('.rail a.nav')].map((a) => a.textContent)
                .filter((name) => name.startsWith('Example'))]""")
        assert shown == [site.page, "Example App · Nora", app.name, "IFRAME", [app.name, wiki.name]]
        assert len(site.begun) == 1

        # In a narrow, short window every place can still be come to.
        await page.size(820, 600)
        for place in (".nav.nora", ".nav.settings"):
            await page.js(f"document.querySelector('.rail {place}').scrollIntoView()")
            assert await page.js(f"""const at = document.querySelector('.rail {place}');
                const b = at.getBoundingClientRect(), x = b.x + b.width / 2;
                return scrollY === 0 && b.top >= 0 && b.bottom <= innerHeight
                    && at.contains(document.elementFromPoint(x, b.y + b.height / 2));"""), place
        await page.size(1280, 900)

        # The session ends while the page is open, and the app forgets who is there.
        site.sessions.end("generated-session")
        await page.call("Network.deleteCookies", name="app_name", url=app.url)
        await page.js("location.reload()", app.url)
        await page.sign_in(site)
        await page.until("location.pathname.startsWith('/apps/')")
        await page.until(HELLO, app.url)
        # Asked once by the frame that found nobody, and once by the one after signing in.
        assert (len(site.begun), await page.js("return location.href")) == (3, site.page)

        # Nobody was signed in to begin with: the portal asks first, and the app is not yet there.
        await page.clear()
        await page.go(site.page)
        await page.sign_in(site)
        await page.until(HELLO, app.url)
        assert (len(site.begun), await page.js("return location.href")) == (4, site.page)


async def test_the_app_holds_the_pointer_and_the_screen_and_nothing_of_the_portal(
    built: Path, tmp_path: Path,
) -> None:
    async with _site(built) as site, _tab(tmp_path) as page:
        app = site.apps[0]
        await _signed_in(page, site)
        await page.go(site.page)
        await page.until(HELLO, app.url)

        async def inside(code: str) -> Any:
            return await page.js(code, app.url)

        held = """const said = new Promise((r) => { document.addEventListener('%schange', () => r(
            document.%sElement === document.body), { once: true });
            document.addEventListener('%serror', () => r('refused'), { once: true }); });
            const asked = document.body.%s(); asked?.catch(() => {}); return await said"""
        assert await inside(held % (("pointerlock", "pointerLock", "pointerlock",
                                     "requestPointerLock"))) is True
        assert await inside("document.exitPointerLock()") is None
        assert await inside(held % (("fullscreen", "fullscreen", "fullscreen",
                                     "requestFullscreen"))) is True
        assert await inside("await document.exitFullscreen()") is None

        # Nothing of the portal can be read, and none of what is the person's own can be used.
        tried = """try { %s; return 'done' } catch (e) { return e.name }"""
        for code in ("parent.document.title", "parent.location.href", "top.localStorage.length",
                     "top.location.href = 'about:blank'", "top.location.replace('about:blank')"):
            assert await inside(tried % code) == "SecurityError", code
        assert await inside("""return ['microphone', 'camera', 'geolocation', 'clipboard-read',
            'display-capture'].filter((one) => document.featurePolicy.allowsFeature(one))""") == []
        # Not every Chromium can share, and one that cannot does not know the name.
        assert await inside("""const known = document.featurePolicy.features();
            return ['fullscreen', 'autoplay', 'clipboard-write', 'web-share', 'screen-wake-lock']
                .filter((one) => (one !== 'web-share' || known.includes(one))
                    && !document.featurePolicy.allowsFeature(one))""") == []

        # A link of the app's opens in a tab, which reaches the app and never the portal around it.
        assert await inside("""const tab = open('/enter');
            await new Promise((r) => tab.addEventListener('load', r));
            try { const app = tab.eval('opener.document.title');
                  tab.eval("opener.top.location.href = 'about:blank'"); return app }
            catch (e) { return [tab.eval('opener.document.title'), e.name] }
            finally { tab.close() }""") == ["in", "SecurityError"]
        await inside("""const link = document.createElement('a'); link.href = 'about:blank';
            link.target = '_top'; document.body.append(link); link.click(); link.remove()""")
        await asyncio.sleep(0.5)
        assert await page.js("return location.href") == site.page

        # A form reaches the app's own script and its own server, and not the portal's window.
        assert await inside("""document.body.insertAdjacentHTML('beforeend',
                '<form target="_top"><input name="note"><button>Keep</button></form>');
            const form = document.querySelector('form'); let heard = 0;
            form.addEventListener('submit',
                (e) => { heard++; e.preventDefault(); }, { once: true });
            form.querySelector('button').click(); form.querySelector('button').click();
            form.target = '_self'; return heard""") == 1
        await asyncio.sleep(0.5)
        assert await page.js("return location.href") == site.page
        await inside("document.querySelector('form').requestSubmit()")
        await page.until("location.search === '?note='", app.url)

        # In a frame of its own the app shows its own page, and none of the portal's.
        pages = [site.portal + path for path in (
            "/", "/sign-in", "/sign-in/issuer/consent", "/sign-in/issuer/login")]
        for url in (app.url, *pages):
            await inside(f"""const it = document.createElement('iframe'); it.src = '{url}';
                const there = new Promise((r) => {{ it.onload = r; }}); document.body.append(it);
                await there""")
        assert await page.refused() == pages

        # Nor does the portal show anything else in the app's place, its own pages among it.
        for elsewhere in (f"{site.portal}/you", app.url.replace("//app.", "//other.")):
            await inside(f"location.href = '{elsewhere}'")
            for _ in range(WAIT * 10):
                if elsewhere in await page.refused():
                    break
                await asyncio.sleep(0.1)
            else:
                pytest.fail(f"the portal shows {elsewhere} in the app's place")
            await page.go(site.page)
            await page.until(HELLO, app.url)
