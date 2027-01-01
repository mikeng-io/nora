"""How a credential is tried at its service before it counts (docs/design/system/connections.md):
by the call Nora makes there anyway, in its smallest form. Nothing of an answer is logged or
raised, for a service may quote the key in it."""

from __future__ import annotations

import functools
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import aiohttp

from nora.app.known_services import (
    DISCORD,
    EXA,
    GOOGLE_MAPS,
    TAVILY,
    TELEGRAM,
    known_services,
    tried_model,
)
from nora.domain.connections import OutsideAccount, model_service
from nora.domain.credentials import SecretValue
from nora.domain.usage import measured, told_model
from nora.platform.discord.self_id import render_handle
from nora.platform.discord.send import DEFAULT_API_BASE as DISCORD_API
from nora.platform.telegram.bot_api import (
    DEFAULT_BASE_URL,
    BotApi,
    BotApiError,
    BotApiRefusedError,
)

if TYPE_CHECKING:
    from nora.config import Config

log = logging.getLogger("nora.app.connection_trials")

TrialEnd = Literal["works", "turned_away", "no_answer", "failed"]
#: Long enough for a model that thinks before its first word.
_SECONDS = 30.0
#: Some models refuse a smaller share of an answer.
_FEW_TOKENS = 16
#: A place every map knows: what is asked for is only whether the key is taken.
_ANYWHERE = "Victoria Peak"
#: A model that is not there or cannot talk, asked with a key that was taken.
_NOT_OF_THE_KEY = frozenset({400, 404, 422})
_BOT_TOKEN = re.compile(r"\d{1,20}:[A-Za-z0-9_-]{1,128}")
_DISCORD_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,256}")
_DISCORD_ID = re.compile(r"[0-9]{1,20}")


@dataclass(frozen=True)
class Tried:
    """`account` where the service says whose it is."""

    end: TrialEnd
    account: OutsideAccount | None = None


Trial = Callable[[SecretValue], Awaitable[Tried]]


@dataclass(frozen=True)
class _Asked:
    """One request, and how what came back is read."""

    url: str
    headers: Mapping[str, str]
    body: Mapping[str, Any] | None = None
    query: Mapping[str, str] | None = None
    #: What else says that the key was taken: a refusal of what was asked for.
    taken: frozenset[int] = frozenset()


async def _ask(what: str, asked: _Asked) -> tuple[TrialEnd, Any]:
    """Ask once. One that is busy or broken said nothing about the key."""
    status, text = 0, ""
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_SECONDS)) as session,
            session.request(
                "GET" if asked.body is None else "POST", asked.url, json=asked.body,
                headers=asked.headers, params=asked.query,
                # The key goes to the address in the settings and to no other.
                allow_redirects=False) as response,
        ):
            status, text = response.status, await response.text()
    except (aiohttp.ClientError, TimeoutError, UnicodeDecodeError) as exc:
        log.info("%s gave no answer (%s)", what, type(exc).__name__)
        return "no_answer", None
    log.info("%s answered %d", what, status)
    if status in (401, 403) or (status == 400 and "API_KEY_INVALID" in text):
        return "turned_away", None
    if status == 429 or status >= 500:
        return "no_answer", None
    if status in asked.taken:
        return "works", None
    if status != 200:
        return "failed", None
    try:
        return "works", json.loads(text)
    except ValueError:
        return "failed", None


async def _model(cfg: Config, service: str, value: SecretValue) -> Tried:
    """A word of the model that is asked there, since some list their models without a key."""
    address, model = tried_model(cfg, service)
    address = address.rstrip("/")
    provider = next(
        (p for name, p in cfg.known_providers.items() if model_service(name) == service), None)
    headers = {**(provider.headers if provider else {}),
               "Authorization": f"Bearer {value.reveal()}"}
    if provider is not None and provider.session_header:
        headers[provider.session_header] = f"ses_{uuid.uuid4().hex}"
    # Of one nothing is sent to yet a listed model is asked, and any may refuse to talk.
    taken = _NOT_OF_THE_KEY if model is None else frozenset[int]()
    if model is None:
        end, listed = await _ask(service, _Asked(f"{address}/models", headers, taken=taken))
        if end != "works":
            return Tried(end)
        model = _first_model(listed)
    with measured("other", told_model(model)) as call:
        end, answer = await _ask(service, _Asked(
            f"{address}/chat/completions", headers, {
                "model": model, "max_tokens": _FEW_TOKENS, "stream": False,
                "messages": [{"role": "user", "content": "Say yes."}]}, taken=taken))
        if not isinstance(answer, dict) or not answer.get("choices"):
            call.refused()
        else:
            call.answered(answer.get("model"))
            used = answer.get("usage")
            used = used if isinstance(used, dict) else {}
            call.tell(input=used.get("prompt_tokens"), output=used.get("completion_tokens"))
    if end == "works" and not (isinstance(answer, dict) and answer.get("choices")) and not (
            taken and answer is None):
        return Tried("failed")  # such as an error in the body of a 200
    return Tried(end)


def _first_model(listed: Any) -> str:
    models = listed.get("data") if isinstance(listed, dict) else None
    first = models[0] if isinstance(models, list) and models else None
    named = first.get("id") if isinstance(first, dict) else None
    return named if isinstance(named, str) else "any"


async def _tavily(cfg: Config, value: SecretValue) -> Tried:
    end, _ = await _ask("Tavily", _Asked(
        cfg.search.tavily.url, {"Authorization": f"Bearer {value.reveal()}"},
        {"query": _ANYWHERE, "max_results": 1, "search_depth": "basic"}))
    return Tried(end)


async def _exa(cfg: Config, value: SecretValue) -> Tried:
    end, _ = await _ask("Exa", _Asked(
        cfg.search.exa.url, {"x-api-key": value.reveal()},
        {"query": _ANYWHERE, "numResults": 1, "type": "auto"}))
    return Tried(end)


async def _maps(cfg: Config, value: SecretValue) -> Tried:
    """Every part of it that is used here, for a key may be good for one alone."""
    if cfg.route.enabled:
        end, _ = await _ask("Google Places", _Asked(cfg.route.places_url, {
            "X-Goog-Api-Key": value.reveal(), "X-Goog-FieldMask": "places.id",
        }, {"textQuery": _ANYWHERE, "maxResultCount": 1}))
        if end != "works":
            return Tried(end)
    if cfg.presence.geocode_provider == "google":
        end, answer = await _ask("Google Geocoding", _Asked(
            cfg.presence.google_geocode_url, {},
            query={"address": _ANYWHERE, "key": value.reveal()}))
        said = answer.get("status") if isinstance(answer, dict) else None
        if end == "works" and said != "OK":
            end = "turned_away" if said == "REQUEST_DENIED" else "no_answer"
        return Tried(end)
    return Tried("works")


async def _telegram(value: SecretValue, *, base_url: str = DEFAULT_BASE_URL) -> Tried:
    """Whose bot it is, by its unchanging id."""
    # Anything that is no token is never sent: it would be a part of the address.
    if not _BOT_TOKEN.fullmatch(value.reveal()):
        return Tried("turned_away")
    api = BotApi(value.reveal(), base_url=base_url)
    try:
        me = await api.call("getMe", timeout=_SECONDS)
    except BotApiRefusedError as exc:
        log.info("Telegram answered %d", exc.code)
        return Tried("turned_away" if exc.code in (401, 404) else
                     "no_answer" if exc.code == 429 or exc.code >= 500 else "failed")
    except BotApiError:
        return Tried("no_answer")
    finally:
        await api.close()
    if not isinstance(me, dict) or me.get("is_bot") is not True or type(me.get("id")) is not int:
        return Tried("failed")
    name = me.get("username")
    return Tried("works", OutsideAccount(
        str(me["id"]), f"@{name}" if isinstance(name, str) else str(me["id"])))


async def _discord(value: SecretValue, *, base_url: str = DISCORD_API) -> Tried:
    """Whose bot it is, by its unchanging id."""
    # Anything that is no token is never sent: it could break out of the header.
    if not _DISCORD_TOKEN.fullmatch(value.reveal()):
        return Tried("turned_away")
    end, me = await _ask("Discord", _Asked(
        f"{base_url}/users/@me", {"Authorization": f"Bot {value.reveal()}"}))
    if end != "works":
        return Tried(end)
    key = me.get("id") if isinstance(me, dict) else None
    if not isinstance(key, str) or not _DISCORD_ID.fullmatch(key):
        return Tried("failed")
    return Tried("works", OutsideAccount(
        key, render_handle(me.get("username"), me.get("discriminator")) or key))


def trials(cfg: Config) -> Mapping[str, Trial]:
    """How each service that can be connected here is asked."""
    asked: dict[str, Trial] = {
        TAVILY: functools.partial(_tavily, cfg), EXA: functools.partial(_exa, cfg),
        GOOGLE_MAPS: functools.partial(_maps, cfg),
        TELEGRAM: _telegram, DISCORD: _discord}
    for service in known_services(cfg):
        if service.use == "models":
            asked[service.id] = functools.partial(_model, cfg, service.id)
    return asked
