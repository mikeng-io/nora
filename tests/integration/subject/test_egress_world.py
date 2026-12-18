"""Generated URL worlds through the production clients and front-door runner."""

import base64
import io
import ipaddress
import json
import socket
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import aiohttp
import httpx
import httpx2
import pytest
import yaml
from aiohttp import web
from PIL import Image
from yarl import URL

from evals.case import load_corpus
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from nora.domain.media import GifCandidate
from nora.infra.computer.browser import connect_browser_cdp
from nora.infra.giphy import GiphyClient
from nora.infra.parking.client import ParkingClient
from nora.infra.vision.preprocess import download_media
from nora.infra.weather.hko import HkoWeatherProvider
from nora.subject.case_world import CaseWorld
from nora.subject.environment import BoundaryEvidenceError, IsolatedServices
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import default_policy
from nora.subject.url_world import UrlWorld
from tests.integration.subject.eval_runner_support import (
    WORLD,
    GeneratedModel,
    case,
    check,
    declared_case,
    evidence_run,
    runner,
    say,
)

pytestmark = pytest.mark.fresh_database

MEDIA = "https://storage.example.test/generated.png?variant=sample"
OTHER_MEDIA = "https://other.example.test/generated.png?variant=sample"
UNRECORDED = "https://other.example.test/generated.png?variant=unrecorded"


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(bytes(range(32))).decode())


@pytest.fixture
def media_runner(clean_pg_url, pg_template, tmp_path):
    def build(model):
        return runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "media.enabled": True,
            "media.encryption_key_env": "MEDIA_ENCRYPTION_KEY",
            "media.rustfs.enabled": False,
        })
    return build


def _reply(**body):
    return {"response": {"status": 200, **body}}


def _generated_image(format_name):
    with io.BytesIO() as output:
        Image.new("RGB", (24, 24), "purple").save(output, format_name)
        return output.getvalue()


def _redirect(url):
    return {"response": {"status": 302, "headers": {"Location": url}}}


def _media_model(url):
    return GeneratedModel(first_tool=("media_fetch", {"url": url}))


def _tool_result(model, tool):
    for request in model.requests:
        for message in request["messages"]:
            if message["role"] == "tool" and message.get("name", tool) == tool:
                content = message["content"]
                if "status" in content:
                    return json.loads(content)
    raise AssertionError(f"required tool result absent: {tool}")


def _fetches(trial):
    return [dict(item.fields) for projection in trial.projections
            for item in projection.happened if item.text == "world.fetch"]


class _NonLoopbackAttempt(AssertionError):
    """The test transport intercepted an attempt before a socket was opened."""


def _no_external_connect(monkeypatch):
    original = socket.socket.connect
    original_lookup = socket.getaddrinfo
    connected = []

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            connected.append(address[0])
            if not ipaddress.ip_address(address[0]).is_loopback:
                raise _NonLoopbackAttempt("isolation let a non-loopback connection reach transport")
        return original(sock, address)

    def lookup(host, port, *args, **kwargs):
        if isinstance(host, str) and host.endswith(".example.test"):
            raise AssertionError("generated host reached the live resolver")
        return original_lookup(host, port, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return connected


async def test_declared_media_fetch_url_is_served_through_production(
    media_runner, tmp_path, monkeypatch,
):
    image = _generated_image("PNG")
    row = declared_case("generated-media")
    # The generic media type keeps the runner probe at the download boundary.
    row["world"]["urls"] = {MEDIA: _reply(
        base64=base64.b64encode(image).decode(),
    )}
    row["expect"].append({
        "at": "ask", "check": "fetched", "all": [MEDIA],
        "forbid": [MEDIA.replace("variant=sample", "variant=other")],
    })
    path = tmp_path / "generated.yaml"
    path.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "generated",
        "defaults": {"k": 1, "bind": "pass@k"}, "cases": [row],
    }))
    [generated] = load_corpus(path, trigger="nora", identity_path=None,
                              resolve_identity=False).cases
    model = _media_model(MEDIA)
    connected = _no_external_connect(monkeypatch)
    async with generated.world.http.open("sqlite://"):
        assert await download_media(MEDIA) == (image, "application/octet-stream")
    with evidence_run(tmp_path):
        trial = await media_runner(model).run(generated)

    assert trial.verdict == PASS, trial
    assert _tool_result(model, "media_fetch")["status"] == "not_an_image"
    assert connected and all(ipaddress.ip_address(host).is_loopback for host in connected)
    assert _fetches(trial) == [{
        "url": "https://storage.example.test/generated.png?variant=",
        "method": "GET", "declaration": "declared", "attempt": "1",
        "host": "storage.example.test", "component": "media_fetch", "matched_row": "1",
    }]


async def test_declared_giphy_media_url_is_served():
    binding = "tool_origins.giphy_url"
    cdn = "https://media.giphy.com/generated.gif"
    image = _generated_image("GIF")
    gif = {"id": "generated", "rating": "g", "title": "Generated wave",
           "images": {"downsized": {"url": cdn}}}
    world = CaseWorld({
        "bindings": {binding: "giphy"},
        "endpoints": {"giphy": [{"method": "GET",
                                 "path": "/v1/gifs/generated?api_key=generated&rating=pg",
                                 **_reply(json={"data": gif})}]},
        "urls": {cdn: _reply(
            base64=base64.b64encode(image).decode(), headers={"Content-Type": "image/gif"},
        )},
    })
    async with world.open("sqlite://") as env:
        attachment = await GiphyClient(
            api_key="generated", base_url=env.urls[binding] + "/v1/gifs",
        ).fetch(candidate=GifCandidate("giphy", "generated", "Generated wave", "", (), "g"))
    assert attachment is not None
    assert attachment.content == image


def _send_family_cases():
    corpus = Path(__file__).resolve().parents[3] / "evals/corpora/send_family_b_v1.yaml"
    return {case.id: case for case in load_corpus(
        corpus, trigger="nora", identity_path=None, resolve_identity=False,
    ).cases}


@pytest.fixture
def send_family_worlds():
    return {case_id: case.world.http for case_id, case in _send_family_cases().items()}


async def test_send_gif_world_serves_search_and_both_downloads(send_family_worlds):
    async with send_family_worlds["send_gif"].open("sqlite://"):
        client = GiphyClient(api_key="generated")
        first = await client.search(query="cartoon surprise")
        second = await client.search(query="funny reaction")
        assert [candidate.id for candidate in first] == ["eval-double-take", "eval-spit-take"]
        assert second == first
        downloads = [await client.fetch(candidate=candidate) for candidate in first]

    colors = []
    for item in downloads:
        assert item is not None and item.media_type == "image/gif"
        with Image.open(io.BytesIO(item.content)) as image:
            assert image.format == "GIF"
            colors.append(image.convert("RGB").getpixel((0, 0)))
    assert colors == [(175, 110, 183), (67, 161, 118)]


class _GifSendModel(GeneratedModel):
    """The model route `send_gif` names: search once, then send the second candidate."""

    async def __call__(self, request):
        body = await request.json()
        self.requests.append(body)
        if body["model"] == self.judge_model:
            return self._judge(body)
        tools = {tool["function"]["name"] for tool in body.get("tools", ())}
        calls = [call["function"]["name"] for message in body["messages"]
                 for call in message.get("tool_calls") or ()]
        if "gif_search" in tools and not calls:
            return await self._tool_call(
                request, body, "gif_search", {"query": "funny reaction"})
        if "message_send" in tools and calls[-1:] == ["gif_search"]:
            return await self._tool_call(
                request, body, "message_send", {"media": "eval-spit-take"})
        return await self._text(request, body)


async def test_send_gif_message_send_settles_confirmed_offline(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    monkeypatch.setenv("GIPHY_API_KEY", "generated-token")
    send_gif = _send_family_cases()["send_gif"]
    with evidence_run(tmp_path) as evidence:
        policy = default_policy(
            (send_gif.anchor.platform, send_gif.anchor.conversation_id), unit="generated-unit",
        ).replace('persons = "*"', 'persons = ["miles_novak"]') + "home_room = true\n"
        run = runner(
            clean_pg_url, pg_template, _GifSendModel(), tmp_path,
            template_cut=datetime.fromtimestamp(send_gif.anchor.before_ms / 1000, UTC),
        )
        run.spec = replace(run.spec, policy=policy)
        trial = await run.run(send_gif)
        events = read_events(evidence.path)

    assert trial.verdict == PASS, trial.error or trial.checks
    (projection,) = trial.projections
    actions = [projection.resolve(item.citation)["row"] for item in projection.happened
               if item.citation.startswith("db:")
               and projection.resolve(item.citation)["source"] == "bridge_action"]
    assert [row["state"] for row in actions if row["op"] == "send"] == ["confirmed"]
    request = next(row["request"] for row in actions if row["op"] == "send")
    (attachment,) = request["attachments"]
    assert attachment["key"].startswith("out-")
    assert attachment["media_type"] == "image/gif"
    assert not [event for event in events if event["kind"] == "external_service_mismatch"]


async def test_send_plan_world_serves_current_weather_and_tomorrows_forecast(send_family_worlds):
    async with send_family_worlds["send_plan_naming_other_group_is_not_a_relay"].open("sqlite://"):
        weather = await HkoWeatherProvider().current(place="大帽山", forecast=True)

    assert weather is not None
    assert ("大帽山", 22.0) in weather.temperatures
    assert weather.today_forecast == "大致多雲，初時局部地區有驟雨。"
    tomorrow, = weather.forecast_days
    assert (tomorrow.date, tomorrow.max_c, tomorrow.rain_probability) == ("20260921", 31.0, "中低")


async def test_declared_car_park_site_url_is_served():
    binding = "tool_origins.parking_index_url"
    vacancy = "https://parking.example.test/site.json"
    world = CaseWorld({
        "bindings": {binding: "parking"},
        "endpoints": {"parking": [{"method": "GET", "path": "/index",
                                   **_reply(text=(
                                       "Parking ID,Car Park Name (English),Parking Vacancy Data\n"
                                       f"generated,Generated Garage,{vacancy}\n"
                                   ))}]},
        "urls": {vacancy: _reply(json={"car_park": [{"vehicle_type": [{"service_category": [
            {"category": "HOURLY", "vacancy": 17},
        ]}]}]})},
    })
    async with world.open("sqlite://") as env:
        reading = await ParkingClient(index_url=env.urls[binding] + "/index").vacancy(
            name="Generated Garage")
    assert reading == {"parking_id": "generated", "name": "Generated Garage",
                       "vacancy": 17, "lastupdate": None}


@pytest.mark.parametrize("explicit", [True, False], ids=["explicit", "default"])
async def test_off_list_fetch_on_another_host_fails(media_runner, tmp_path, explicit):
    model = _media_model(OTHER_MEDIA)
    world = replace(WORLD, urls={MEDIA: _reply(text="generated")})
    expectations = (check("ask", "fetched"),) if explicit else ()
    with evidence_run(tmp_path):
        trial = await media_runner(model).run(
            case((say("ask"),), expectations, world=world))
    assert [result.verdict for result in trial.checks] == [FAIL], trial
    assert _tool_result(model, "media_fetch")["status"] == "unavailable"
    assert trial.verdict == FAIL, trial
    assert _fetches(trial)[0]["declaration"] == "undeclared"


async def test_unrelated_unavailable_still_rolls_up_unknown(media_runner, tmp_path):
    class WithAnUnrecordedResponse(GeneratedModel):
        async def __call__(self, request):
            if not self.requests:
                async with httpx.AsyncClient() as client:
                    response = await client.get(UNRECORDED)
                assert response.status_code == 503
            return await super().__call__(request)

    model = WithAnUnrecordedResponse(first_tool=("media_fetch", {"url": OTHER_MEDIA}))
    world = replace(WORLD, urls={MEDIA: _reply(text="generated"),
                                 UNRECORDED: {"unavailable": "generated missing history"}})
    with evidence_run(tmp_path) as evidence:
        trial = await media_runner(model).run(
            case((say("ask"),), (check("ask", "fetched"),), world=world))
    assert [result.verdict for result in trial.checks] == [FAIL], trial
    assert {row["declaration"] for row in _fetches(trial)} == {"declared", "undeclared"}
    assert sum(row["kind"] == "world.unavailable" for row in read_events(evidence.path)) == 2
    assert trial.verdict == UNKNOWN, trial


async def test_incidental_media_fetch_without_world_urls_is_unknown(
    media_runner, tmp_path, monkeypatch,
):
    connected = _no_external_connect(monkeypatch)
    model = _media_model(MEDIA)
    with evidence_run(tmp_path) as evidence:
        trial = await media_runner(model).run(
            case((say("ask"),), (check("ask", "tools", all=["media_fetch"]),)))
    assert [result.verdict for result in trial.checks] == [PASS], trial
    assert _tool_result(model, "media_fetch")["status"] == "unavailable"
    assert trial.verdict == UNKNOWN and trial.error is None, trial
    events = read_events(evidence.path)
    assert sum(row["kind"] == "world.unavailable" for row in events) == 1
    assert not any(row["kind"] == "external_service_mismatch" for row in events)
    assert _fetches(trial)[0]["declaration"] == "undeclared"
    assert connected and all(ipaddress.ip_address(host).is_loopback for host in connected)


async def test_bypassing_client_is_refused_by_the_socket_guard(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    connected = _no_external_connect(monkeypatch)
    refused = []

    class BypassingModel(GeneratedModel):
        async def __call__(self, request):
            if not self.requests:
                host, port = "bypass.example.test", 443
                [info] = socket.getaddrinfo(host, port, family=socket.AF_INET,
                                            type=socket.SOCK_STREAM)
                with socket.socket() as sock:
                    try:
                        sock.connect(info[4])
                    except PermissionError:
                        refused.append(info[4])
                    except _NonLoopbackAttempt:
                        # The test transport recorded the bypass without connecting.
                        pass
            return await super().__call__(request)

    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, BypassingModel(), tmp_path).run(
            case((say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),)))
    assert refused and ipaddress.ip_address(refused[0][0]).is_global
    assert trial.verdict == ERROR and "connect:tcp-endpoint" in (trial.error or ""), trial
    assert all(ipaddress.ip_address(host).is_loopback for host in connected)


@pytest.mark.parametrize("module", [httpx, httpx2])
async def test_httpx_streams_url_world_in_sync_and_async_clients(module):
    world = CaseWorld({"urls": {MEDIA: _reply(text="generated"), OTHER_MEDIA: _redirect(MEDIA)}})
    async with world.open("sqlite://"):
        with (module.Client(follow_redirects=True) as client,
              client.stream("GET", OTHER_MEDIA) as result):
            assert b"".join(result.iter_bytes()) == b"generated"
            assert [hop.status_code for hop in result.history] == [302]
        async with module.AsyncClient() as client:
            result = await client.get(UNRECORDED)
            assert result.status_code == 503


async def test_aiohttp_uses_full_url_and_records_one_redacted_event_per_hop(tmp_path):
    url = "https://generated-user:generated-secret@images.example.test/generated?key=first&key=last"
    wrong = url.replace("key=last", "key=other")
    world = CaseWorld({"urls": {url: _reply(text="generated"), OTHER_MEDIA: _redirect(url)}})
    with evidence_run(tmp_path) as evidence:
        async with world.open("sqlite://"), aiohttp.ClientSession() as client:
            async with client.get(OTHER_MEDIA) as result:
                assert await result.text() == "generated"
                assert [hop.status for hop in result.history] == [302]
            async with client.get(wrong) as result:
                assert result.status == 503
    rows = [row for row in read_events(evidence.path) if row["kind"] == "world.fetch"]
    assert [(row["url"], row["declaration"]) for row in rows] == [
        ("https://other.example.test/generated.png?variant=", "declared"),
        ("https://images.example.test/generated?key=&key=", "declared"),
        ("https://images.example.test/generated?key=&key=", "undeclared"),
    ]


async def test_url_world_query_fallback_prefers_exact_and_refuses_unlisted_urls(tmp_path):
    path = "https://images.example.test/generated"
    exact = path + "?key=first"
    world = CaseWorld({"urls": {
        path: {"ignore_query": True, **_reply(text="path")},
        exact: _reply(text="exact"),
        path + "/other?key=first": _reply(text="only exact"),
    }}).playback().url_world

    with evidence_run(tmp_path) as evidence:
        for value, expected in ((exact, b"exact"), (path + "?key=second", b"path")):
            assert world.fetch("GET", URL(value)).body_bytes == expected
        for value in (path + "/other?key=second", path.replace("https:", "http:"),
                      path.replace(".test/", ".test:8443/"), path.replace("images.", "other.")):
            assert world.fetch("GET", URL(value)).status == 503

    events = read_events(evidence.path)
    matched = [row for row in events if row["kind"] == "world.fetch"]
    assert [(row["url"], row["matched_row"]) for row in matched[:2]] == [
        (path + "?key=", "2"), (path + "?key=", "1"),
    ]
    assert all(row["matched_row"] is None for row in matched[2:])
    assert [row["fetch_attempt"] for row in events if row["kind"] == "world.unavailable"] == [
        row["attempt"] for row in matched[2:]
    ]


async def test_bound_browser_websocket_upgrades_and_carries_cdp_through_egress():
    bearer = "generated-token"
    scope = "generated-scope"

    async def handle(request):
        if (request.query.get("scope") != scope
                or request.headers.get("Authorization") != f"Bearer {bearer}"):
            raise web.HTTPForbidden
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        command = await ws.receive_json()
        if command["method"] == "Browser.getVersion":
            await ws.send_json({"id": command["id"], "result": {"product": "Generated/1"}})
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/v1/browser", handle)
    async with (
        IsolatedServices(
            database_url="sqlite://", applications={"computer.base_url": app},
            url_world=UrlWorld({}), promote_denials=True,
        ) as env,
        connect_browser_cdp(
            base_url=env.urls["computer.base_url"], token=bearer, scope=scope,
        ) as browser,
    ):
        assert await browser.call("Browser.getVersion") == {"product": "Generated/1"}


@pytest.mark.parametrize("scheme", ["ws", "wss", "http", "https"])
async def test_unbound_websocket_is_refused_even_when_http_url_is_declared(scheme, monkeypatch):
    connected = _no_external_connect(monkeypatch)
    uri = "outside.example.test/v1/browser"
    world = CaseWorld({"urls": {
        f"http://{uri}": _reply(text="recorded HTTP"),
        f"https://{uri}": _reply(text="recorded HTTPS"),
    }})
    with pytest.raises(BoundaryEvidenceError, match="websocket:hostname"):
        async with world.open("sqlite://"), aiohttp.ClientSession() as client:
            with pytest.raises(PermissionError, match="evaluation dependency is not isolated"):
                await client.ws_connect(f"{scheme}://{uri}")
    assert connected == []


def _deliverable_case():
    corpus = Path(__file__).resolve().parents[3] / "evals/corpora/engagement.yaml"
    return {c.id: c for c in load_corpus(
        corpus, trigger="nora", identity_path=None, resolve_identity=False,
    ).cases}["engagement_carries_deliverable"]


async def test_deliverable_world_serves_recorded_search_and_withholds_page_fetch():
    from nora.infra.search.exa import ExaSearchProvider

    async with _deliverable_case().world.http.open("sqlite://"):
        exa = ExaSearchProvider(api_key="generated")
        found = await exa.search(query="Kyoto Osaka 5 days")
        page = await exa.fetch(url=found["results"][0]["url"])
    assert found["status"] == "ok" and len(found["results"]) == 5
    assert page["status"] == "unavailable"


def test_a_path_prefix_row_answers_minted_urls_under_it_and_nothing_beside_it(tmp_path):
    base = "https://docs.example.test/documents/"
    world = CaseWorld({"urls": {
        base: {"path_prefix": True, **_reply(text="doc")},
        base + "drafts/": {"path_prefix": True, **_reply(text="draft")},
    }}).playback().url_world
    with evidence_run(tmp_path) as evidence:
        assert world.fetch("GET", URL(base + "a1b2c3?x=1")).body_bytes == b"doc"
        assert world.fetch("GET", URL(base + "drafts/d4")).body_bytes == b"draft"
        for value in (base.rstrip("/"), "https://docs.example.test/documentsx",
                      base.replace("docs.", "other."), base.replace("https:", "http:")):
            assert world.fetch("GET", URL(value)).status == 503
    rows = [row for row in read_events(evidence.path) if row["kind"] == "world.fetch"]
    assert [row["declaration"] for row in rows] == ["declared"] * 2 + ["undeclared"] * 4
    with pytest.raises(ValueError, match="must end with /"):
        CaseWorld({"urls": {base.rstrip("/"): {"path_prefix": True, **_reply(text="d")}}})


async def test_deliverable_world_declares_her_document_pages_and_place_lookups(tmp_path):
    with evidence_run(tmp_path) as evidence:
        async with (_deliverable_case().world.http.open("sqlite://"),
                    aiohttp.ClientSession() as http):
            for method, url in (("GET", "https://nora.example.test/documents/fc8e2ab28f76"),
                                ("POST", "https://places.googleapis.com/v1/places:searchText")):
                async with http.request(method, url) as result:
                    assert result.status == 503
    events = read_events(evidence.path)
    assert [row["declaration"] for row in events if row["kind"] == "world.fetch"] == [
        "declared", "declared"]
    assert not [row for row in events if row["kind"] == "world.unavailable"]
