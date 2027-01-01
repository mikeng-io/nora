"""The keys of providers that are given to Nora: how each is tried at its service, against a
stand-in for it, and that a call made after a change carries the new one without a start."""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from nora.app.composition_models import lane
from nora.app.composition_readers import search_provider
from nora.app.connection_trials import Tried, _discord, trials
from nora.app.given_keys import outside_custody
from nora.app.known_services import DISCORD, TELEGRAM, known_services
from nora.app.raw_clients import _StructuredCompletionClient
from nora.app.startup import StartupError
from nora.config import ConfigError, RouteConfig, load
from nora.config.api import ServiceConfig
from nora.config.custody import CustodyConfig
from nora.config.models import ModelRoute, ProviderConfig
from nora.config.provider_catalog import CATALOG
from nora.config.search import SearchConfig
from nora.domain.connections import NoOutsideKeyError, OutsideAccount
from nora.domain.credentials import SecretValue
from nora.domain.usage import ModelCall, keep_usage
from nora.infra.credentials import make_master_key
from nora.infra.geocode import GoogleGeocoder
from nora.infra.routes.client import RouteClient
from tests.builders import override_config

GOOD, BAD = "planted-good-key", "planted-bad-key"
ANSWER = {"choices": [{"message": {"role": "assistant", "content": "yes"},
                       "finish_reason": "stop", "index": 0}],
          "id": "x", "object": "chat.completion", "created": 1, "model": "m",
          "usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11}}


class Service:
    """Any provider: it keeps each request and turns away every key but `GOOD`."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, Any]] = []
        self.refusal: Callable[[], web.Response] = lambda: web.json_response(
            {"error": f"no such key: {BAD}"}, status=401)
        self.said: Callable[[], web.Response] = lambda: web.json_response(ANSWER)
        #: Whether it lists its models to anybody.
        self.lists_freely = False

    @property
    def keys(self) -> list[str]:
        return [key for _, key, _ in self.asked]

    async def answer(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else dict(request.query)
        key = (request.headers.get("Authorization", "").removeprefix("Bearer ")
               or request.headers.get("x-api-key") or request.headers.get("X-Goog-Api-Key")
               or request.query.get("key", ""))
        self.asked.append((request.path, key, body))
        if key != GOOD and not (self.lists_freely and request.path.endswith("/models")):
            return self.refusal()
        if request.path.endswith("/chat/completions"):
            return self.said()
        if request.path.endswith("/models"):
            return web.json_response({"object": "list", "data": [{"id": "listed-one"}]})
        return web.json_response({"status": "OK", "results": [], "places": [], "routes": []})


@pytest.fixture
async def service(aiohttp_server: Any) -> tuple[Service, str]:
    made, app = Service(), web.Application()
    app.router.add_route("*", "/{rest:.*}", made.answer)
    server = await aiohttp_server(app)
    return made, str(server.make_url("")).rstrip("/")


def _cfg(example_config: Any, url: str, tmp_path: Path, **more: Any) -> Any:
    """Everything that can be given a key here, each at the stand-in, and no key at the host."""
    providers = {"big": ProviderConfig(base_url=f"{url}/big/v1", api_key_env="BIG_KEY_NOBODY_SET"),
                 "small": ProviderConfig(base_url=f"{url}/small/v1", headers={"X-App": "nora"},
                                         api_key_env="SMALL_KEY_NOBODY_SET")}
    return override_config(example_config, {
        "custody": CustodyConfig(instance="nora", public_key="made-up",
                                 master_key_file=tmp_path / "master"),
        "providers": providers,
        "llm": example_config.llm.model_copy(update={
            "provider": "big", "model": "big-one", "base_url": f"{url}/big/v1",
            "api_key_env": "BIG_KEY_NOBODY_SET"}),
        "model_routes": {"reaction": ModelRoute(provider="small", model="small-one")},
        "search": SearchConfig.model_validate({
            "enabled": True, "fetch_provider": ["exa", "tavily"],
            "tavily": {"url": f"{url}/tavily", "extract_url": f"{url}/extract",
                       "api_key_env": "TAVILY_KEY_NOBODY_SET"},
            "exa": {"url": f"{url}/exa", "api_key_env": "EXA_KEY_NOBODY_SET"}}),
        "route": RouteConfig(enabled=True, places_url=f"{url}/places", routes_url=f"{url}/routes",
                             api_key_env="MAPS_KEY_NOBODY_SET"),
        "presence": example_config.presence.model_copy(update={
            "google_geocode_url": f"{url}/geocode", "geocode_api_key_env": "MAPS_KEY_NOBODY_SET"}),
        **more})


#: What the release knows by itself, beside those of the file.
KNOWN = [f"models.{name}" for name in CATALOG]
SERVICES = ("models.big", "models.small", "tavily", "exa", "google_maps")


@pytest.mark.parametrize("which", SERVICES)
async def test_a_key_is_tried_by_a_real_call_and_a_wrong_one_is_turned_away(
    example_config: Any, service: tuple[Service, str], tmp_path: Path, which: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    there, url = service
    cfg = _cfg(example_config, url, tmp_path)
    assert {s.id for s in known_services(cfg) if s.connects} == {*SERVICES, *KNOWN}
    trial = trials(cfg)[which]
    with caplog.at_level(logging.DEBUG):
        assert ((await trial(SecretValue(GOOD))).end, (await trial(SecretValue(BAD))).end) == (
            "works", "turned_away")
    assert there.keys[0] == GOOD and there.keys[-1] == BAD
    if which.startswith("models"):
        path, _, body = there.asked[0]
        name = which.removeprefix("models.")
        assert (path, body["model"]) == (f"/{name}/v1/chat/completions", f"{name}-one")
    if which == "google_maps":
        # One key serves both, so it has to be good for both.
        assert [path for path, _, _ in there.asked] == ["/places", "/geocode", "/places"]
    # The stand-in's own access log is not Nora's.
    said = "\n".join(repr(vars(r)) for r in caplog.records if r.name != "aiohttp.access")
    assert "answered 401" in said and GOOD not in said and BAD not in said


@pytest.mark.parametrize(("refusal", "end"), [
    (lambda: web.json_response({"error": {"details": [{"reason": "API_KEY_INVALID"}]}},
                               status=400), "turned_away"),
    (lambda: web.Response(status=403), "turned_away"),
    (lambda: web.Response(status=429), "no_answer"),
    (lambda: web.Response(status=503), "no_answer"),
    (lambda: web.Response(status=404), "failed"),
    (lambda: web.Response(status=302, headers={"Location": "/elsewhere"}), "failed"),
    (lambda: web.Response(text="not json"), "failed"),
    (lambda: web.json_response({"error": "no credit"}), "failed"),
])
async def test_only_an_answer_counts_as_working(
    example_config: Any, service: tuple[Service, str], tmp_path: Path, refusal: Any, end: str,
) -> None:
    there, url = service
    there.refusal = refusal
    tried = await trials(_cfg(example_config, url, tmp_path))["models.big"](SecretValue(BAD))
    assert (tried.end, len(there.asked)) == (end, 1)


@pytest.mark.parametrize("lists_freely", [True, False])
async def test_a_provider_nothing_is_sent_to_yet_is_listed_and_its_key_is_tried(
    example_config: Any, service: tuple[Service, str], tmp_path: Path, lists_freely: bool,
) -> None:
    there, url = service
    there.lists_freely = lists_freely
    cfg = _cfg(example_config, url, tmp_path, model_routes={})
    big, small, *_ = [s for s in known_services(cfg) if s.use == "models"]
    assert (big.id, big.enabled, big.connects) == ("models.big", True, True)
    assert (small.id, small.enabled, small.connects) == ("models.small", False, True)

    trial = trials(cfg)[small.id]
    assert (await trial(SecretValue(GOOD))).end == "works"
    path, _, body = there.asked[-1]
    assert (path, body["model"]) == ("/small/v1/chat/completions", "listed-one")
    assert (await trial(SecretValue(BAD))).end == "turned_away"
    # The first it lists may be one that cannot talk, which says nothing against the key.
    for status, end in ((400, "works"), (404, "works"), (402, "failed"), (500, "no_answer")):
        there.said = functools.partial(web.Response, status=status)
        assert (await trial(SecretValue(GOOD))).end == end


@pytest.mark.parametrize(("provider", "which"), [("", "models"), ("small", "models.small")])
async def test_a_key_is_tried_at_its_provider_before_anybody_gave_her_a_model(
    example_config: Any, service: tuple[Service, str], tmp_path: Path, provider: str, which: str,
) -> None:
    """The file names an address of its own, or she started between the provider and the model."""
    there, url = service
    cfg = _cfg(example_config, url, tmp_path, model_routes={})
    cfg = override_config(cfg, {"llm": cfg.llm.model_copy(update={
        "provider": provider, "model": "",
        "base_url": f"{url}/{provider or 'own'}/v1"})})
    assert which in {s.id for s in known_services(cfg) if s.connects}
    trial = trials(cfg)[which]
    assert (await trial(SecretValue(GOOD))).end == "works"
    path, _, body = there.asked[-1]
    assert (path, body["model"]) == (f"/{provider or 'own'}/v1/chat/completions", "listed-one")
    assert (await trial(SecretValue(BAD))).end == "turned_away"


def test_while_no_provider_is_chosen_nothing_without_a_name_is_listed(
    example_config: Any, tmp_path: Path,
) -> None:
    cfg = _cfg(example_config, "http://stand-in.invalid", tmp_path, model_routes={})
    cfg = override_config(cfg, {"llm": cfg.llm.model_copy(update={
        "provider": "", "model": "", "base_url": ""})})
    assert [s.id for s in known_services(cfg) if s.use == "models"] == [
        "models.big", "models.small", *KNOWN]


async def test_a_service_nobody_answers_at_is_no_answer(
    example_config: Any, tmp_path: Path, unused_tcp_port: int,
) -> None:
    cfg = _cfg(example_config, f"http://127.0.0.1:{unused_tcp_port}", tmp_path)
    assert (await trials(cfg)["tavily"](SecretValue(GOOD))).end == "no_answer"


async def test_a_key_that_changed_is_carried_by_the_next_call(
    example_config: Any, service: tuple[Service, str], tmp_path: Path,
) -> None:
    there, url = service
    cfg, now = _cfg(example_config, url, tmp_path), {"key": ""}

    async def _key() -> str:
        if not now["key"]:
            raise NoOutsideKeyError("none")
        return now["key"]

    cfg.use_given_keys(lambda _service: _key)
    wired = lane(cfg)
    searching = search_provider(cfg)
    assert searching is not None and wired.model_client_for("reaction") is not wired.client
    routes = RouteClient(api_key=_key, routes_url=f"{url}/routes", places_url=f"{url}/places")
    places = GoogleGeocoder(api_key=_key, url=f"{url}/geocode")

    async def talk() -> None:
        await wired.client.chat.completions.create(
            model="big-one", messages=[{"role": "user", "content": "hello"}])

    with pytest.raises(NoOutsideKeyError):
        await talk()
    assert (await searching.search(query="tea"))["status"] == "unavailable"
    assert (await searching.fetch(url="https://example.org"))["status"] == "unavailable"
    assert (await routes._resolver.resolve("somewhere")).status == "unavailable"
    assert await places._fetch(22.3, 114.1, "en") is None
    assert there.asked == []

    now["key"] = GOOD
    await talk()
    assert (await searching.search(query="tea"))["status"] == "nothing_found"
    assert (await routes._resolver.resolve("somewhere")).status == "not_found"
    await places._fetch(22.3, 114.1, "en")
    assert there.keys == [GOOD] * 4


def test_the_hosts_key_holds_whatever_was_given(
    example_config: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _cfg(example_config, "http://service.invalid", tmp_path)
    monkeypatch.setenv("TAVILY_KEY_NOBODY_SET", "held-at-the-host")

    async def _given() -> str:
        return GOOD

    cfg.use_given_keys(lambda _service: _given)
    assert cfg.key_for("tavily", "held-at-the-host") == "held-at-the-host"
    searching = search_provider(cfg)
    assert searching is not None and searching._api_key == "held-at-the-host"


def test_a_start_needs_the_models_key_at_the_host_unless_it_can_be_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, example_config_path: Path,
) -> None:
    monkeypatch.delenv("OMNIROUTE_API_KEY", raising=False)
    text = example_config_path.read_text()
    (tmp_path / "secret.toml").write_text("")
    (tmp_path / "secret.toml").chmod(0o600)
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ConfigError, match="OMNIROUTE_API_KEY"):
        load(path)
    path.write_text(f'{text}\n[custody]\ninstance = "nora"\npublic_key = "made-up"\n'
                    'master_key_file = "/run/master"\n')
    assert load(path).custody.on
    path.write_text(f'{text}\n[custody]\ninstance = "nora"\n')
    with pytest.raises(ConfigError, match="needs instance, public_key and master_key_file"):
        load(path)


async def test_a_start_is_refused_where_what_is_given_would_never_open(
    example_config: Any, tmp_path: Path,
) -> None:
    file, other = tmp_path / "master", make_master_key(tmp_path / "other")

    async def refused() -> str:
        with pytest.raises(StartupError) as why:
            await outside_custody(override_config(example_config, {"custody": CustodyConfig(
                instance="nora", public_key=other.text, master_key_file=file)}),
                None)  # type: ignore[arg-type]  # no database is asked before the keys are right
        return str(why.value)

    assert "cannot be read" in await refused()
    make_master_key(file)
    assert "is not the public half of the master key" in await refused()
    file.chmod(0o640)
    assert "must be a file of mode 0600 or 0400" in await refused()


def _told(took: list[ModelCall]) -> list[tuple[Any, ...]]:
    return [(c.model, c.served_model, c.outcome, c.input_tokens, c.output_tokens) for c in took]


async def test_the_trial_of_a_models_key_is_a_call_in_the_usage_record(
    example_config: Any, service: tuple[Service, str], tmp_path: Path,
) -> None:
    took: list[ModelCall] = []
    keep_usage(took.append)
    there, url = service
    trial = trials(_cfg(example_config, url, tmp_path))["models.big"]
    await trial(SecretValue(GOOD))
    await trial(SecretValue(BAD))
    there.said = lambda: web.json_response({**ANSWER, "usage": "much", "model": "a\0b"})
    await trial(SecretValue(GOOD))
    assert _told(took) == [("big-one", "m", "ok", 9, 2), ("big-one", None, "failed", None, None),
                           ("big-one", None, "ok", None, None)]


async def test_each_call_is_recorded_whatever_becomes_of_the_key_while_she_runs(
    example_config: Any, service: tuple[Service, str], tmp_path: Path,
) -> None:
    took: list[ModelCall] = []
    keep_usage(took.append)
    there, url = service
    now: dict[str, str | None] = {"key": GOOD}

    async def _key() -> str:
        if now["key"] is None:
            raise NoOutsideKeyError("none")
        return now["key"]

    cfg = _cfg(example_config, url, tmp_path)
    cfg.use_given_keys(lambda _service: _key)
    client = _StructuredCompletionClient(
        client=lane(cfg).client, model="big-one", max_tokens=5, temperature=0,
        timeout_seconds=5, reasoning_effort="none", job="reacting")
    await client.complete(system="s", prompt="p")
    now["key"] = None  # it was paused: a pass whose last call this was did not end well
    with pytest.raises(NoOutsideKeyError):
        await client.complete(system="s", prompt="p")
    now["key"] = GOOD
    await client.complete(system="s", prompt="p")
    assert _told(took) == [("big-one", "m", "ok", 9, 2), ("big-one", None, "failed", None, None),
                           ("big-one", "m", "ok", 9, 2)]
    assert len(there.asked) == 2


BOT_TOKEN = "planted-id.planted-time.planted-secret"  # noqa: S105 — made up


@dataclass
class DiscordThere:
    """Discord's `users/@me`: what it says, and the address and credential of each request."""

    said: Callable[[], web.Response] = lambda: web.json_response(
        {"id": "7001700170", "username": "her_bot", "discriminator": "0042", "bot": True})
    asked: list[tuple[str, str, str]] = field(default_factory=list)
    base: str = ""

    async def answer(self, request: web.Request) -> web.Response:
        self.asked.append((request.method, request.path, request.headers["Authorization"]))
        return self.said()


@pytest.fixture
async def discord_there(aiohttp_server: Any) -> DiscordThere:
    there, app = DiscordThere(), web.Application()
    app.router.add_route("*", "/{rest:.*}", there.answer)
    there.base = str((await aiohttp_server(app)).make_url("/api/v10"))
    return there


async def test_a_token_is_tried_at_discord_and_whose_bot_it_is_is_asked(
    discord_there: DiscordThere,
) -> None:
    tried = await _discord(SecretValue(BOT_TOKEN), base_url=discord_there.base)
    assert tried == Tried("works", OutsideAccount("7001700170", "@her_bot#0042"))
    assert discord_there.asked == [("GET", "/api/v10/users/@me", f"Bot {BOT_TOKEN}")]


@pytest.mark.parametrize(("said", "end"), [
    (lambda: web.Response(status=401, text=BOT_TOKEN), "turned_away"),
    (lambda: web.Response(status=403, text=BOT_TOKEN), "turned_away"),
    (lambda: web.Response(status=429, text=BOT_TOKEN), "no_answer"),
    (lambda: web.Response(status=500, text=BOT_TOKEN), "no_answer"),
    (lambda: web.Response(status=307, headers={"Location": "/elsewhere"}), "failed"),
    (lambda: web.Response(text=f"not json {BOT_TOKEN}"), "failed"),
    (lambda: web.json_response([BOT_TOKEN]), "failed"),
    (lambda: web.json_response({"username": BOT_TOKEN}), "failed"),
    (lambda: web.json_response({"id": 7001700170}), "failed"),
    (lambda: web.json_response({"id": f"7001 {BOT_TOKEN}"}), "failed"),
])
async def test_discord_says_whose_it_is_or_nothing_counts_and_nothing_of_it_is_logged(
    discord_there: DiscordThere, caplog: pytest.LogCaptureFixture, said: Any, end: str,
) -> None:
    discord_there.said = said
    with caplog.at_level(logging.DEBUG):
        tried = await _discord(SecretValue(BOT_TOKEN), base_url=discord_there.base)
    assert tried == Tried(end)
    assert len(discord_there.asked) == 1, "the token goes to no second address"
    told = [repr(vars(r)) for r in caplog.records if r.name == "nora.app.connection_trials"]
    assert len(told) == 1 and "Discord" in told[0]
    assert not [r for r in caplog.records
                if r.name != "aiohttp.access" and "planted" in repr(vars(r))]


async def test_where_discord_is_away_is_no_answer(unused_tcp_port: int) -> None:
    base = f"http://127.0.0.1:{unused_tcp_port}"
    assert (await _discord(SecretValue(BOT_TOKEN), base_url=base)).end == "no_answer"


@pytest.mark.parametrize("no_token", ["two words", "a\r\nX-Other: b", "a/b", "a" * 257])
async def test_what_cannot_be_discords_token_is_never_sent(
    discord_there: DiscordThere, no_token: str,
) -> None:
    tried = await _discord(SecretValue(no_token), base_url=discord_there.base)
    assert (tried.end, discord_there.asked) == ("turned_away", [])


def _takes_a_token(
    example_config: Any, tmp_path: Path, chat: str, *, without: str | None = None,
) -> Any:
    """Settings with which `chat` is given its bot's token here, but for the part `without`."""
    changes = {
        "platform": {f"platforms.{chat}.enabled": True, f"platforms.{chat}.mode": "bridge"},
        "custody": {"custody": CustodyConfig(instance="nora", public_key="made-up",
                                             master_key_file=tmp_path / "master")},
        "api": {"api": example_config.api.model_copy(update={"services": {
            f"{chat}-bridge": ServiceConfig(
                contracts=("system",), collections=("system.own-credentials",), connection=chat,
                recogniser_env="NOBODY_SET")}})}}
    return override_config(example_config, {
        key: value for part, change in changes.items() if part != without
        for key, value in change.items()})


@pytest.mark.parametrize("chat", [DISCORD, TELEGRAM])
@pytest.mark.parametrize(("without", "connects"), [
    (None, True), ("custody", False), ("api", False), ("platform", False)])
def test_a_bots_token_is_taken_where_it_is_sealed_asked_for_and_used(
    example_config: Any, tmp_path: Path, chat: str, without: str | None, connects: bool,
) -> None:
    cfg = _takes_a_token(example_config, tmp_path, chat, without=without)
    assert [s.id for s in known_services(cfg)
            if s.use == "chat" and s.connects] == ([chat] if connects else [])
    assert chat in trials(cfg)


@pytest.mark.parametrize(("mode", "connects"), [("bridge", True), ("direct", False)])
def test_discords_token_is_taken_only_where_a_bridge_is_there_to_ask_for_it(
    example_config: Any, tmp_path: Path, mode: str, connects: bool,
) -> None:
    cfg = override_config(_takes_a_token(example_config, tmp_path, DISCORD),
                          {"platforms.discord.mode": mode})
    [discord] = [s for s in known_services(cfg) if s.id == DISCORD]
    assert (discord.enabled, discord.connects) == (True, connects)
