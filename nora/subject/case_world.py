"""Order-free recorded world responses at the isolated service boundary."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from nora.subject.bridge_stubs import ACTION_OPS, ACTION_OUTCOME_PLATFORMS
from nora.subject.environment import IsolatedServices, UnavailableHit
from nora.subject.url_world import Outside, UrlWorld, decode_base64_body, http_path_key, http_url

_ROW_RESULTS = {"response", "outage", "unavailable"}
_RESPONSE_BODIES = {"json", "chunks", "text", "base64"}
#: Where a request keeps its own row of the log.
_ENTRY = "nora.world.log_entry"


def _object(value: Any, required: set[str], allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - allowed:
        raise ValueError("invalid world schema")
    return value


def _valid_path(path: Any) -> bool:
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return False
    parts = urlsplit(path)
    return not (parts.scheme or parts.netloc or parts.fragment or any(c.isspace() for c in path))


def _validate_response(value: Any) -> None:
    response = _object(value, {"status"}, {"status", "headers"} | _RESPONSE_BODIES)
    status = response["status"]
    if type(status) is not int or not 200 <= status <= 599:
        raise ValueError("invalid world response status")
    if len(_RESPONSE_BODIES & response.keys()) > 1:
        raise ValueError("ambiguous world response")
    if "text" in response and not isinstance(response["text"], str):
        raise ValueError("invalid world response text")
    if "base64" in response:
        decode_base64_body(response["base64"])
    headers = response.get("headers", {})
    if not isinstance(headers, dict) or any(
        not isinstance(k, str)
        or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", k)
        or not isinstance(v, str)
        or "\n" in v
        or "\r" in v
        or k.lower() in {"content-length", "transfer-encoding", "content-encoding"}
        for k, v in headers.items()
    ):
        raise ValueError("invalid world response headers")
    if "chunks" in response and not isinstance(response["chunks"], list):
        raise ValueError("invalid world response chunks")


def _validate_result(row: dict[str, Any]) -> None:
    if len(_ROW_RESULTS & row.keys()) != 1:
        raise ValueError("a world row declares exactly one response, outage or unavailable")
    if "response" in row:
        _validate_response(row["response"])
    elif "outage" in row:
        if type(row["outage"]) is not int or not 400 <= row["outage"] <= 599:
            raise ValueError("invalid world outage status")
    elif not isinstance(row["unavailable"], str) or not row["unavailable"]:
        raise ValueError("invalid world unavailable reason")


def action_outcomes(value: Any) -> dict[str, dict[str, str]]:
    """Validate declared bridge action outcomes in a tag case's world."""
    actions = _object(value, set(), set(ACTION_OUTCOME_PLATFORMS))
    validated = {}
    for platform, declaration in actions.items():
        outcomes = _object(declaration, set(), set(ACTION_OPS))
        if any(state not in ("rejected", "uncertain") for state in outcomes.values()):
            raise ValueError("invalid world action outcome")
        validated[platform] = dict(outcomes)
    return validated


def _validate(data: Any) -> None:
    root = _object(data, set(), {"bindings", "endpoints", "urls"})
    if "urls" in root:
        urls = root["urls"]
        if not isinstance(urls, dict) or any(not isinstance(url, str) for url in urls):
            raise ValueError("world.urls must map HTTP URLs to results")
        if len({http_url(url) for url in urls}) != len(urls):
            raise ValueError("duplicate world URL")
        path_keys = set()
        for value, item in urls.items():
            row = _object(item, set(), _ROW_RESULTS | {"ignore_query", "path_prefix"})
            _validate_result(row)
            for flag in ("ignore_query", "path_prefix"):
                if flag in row and type(row[flag]) is not bool:
                    raise ValueError(f"world URL {flag} must be a boolean")
            if row.get("ignore_query") is True or row.get("path_prefix") is True:
                url = http_url(value)
                key = http_path_key(url)
                if url.query_string or url.user is not None or key in path_keys:
                    raise ValueError("world URL fallback needs a unique origin and path")
                if row.get("path_prefix") is True and not url.raw_path.endswith("/"):
                    raise ValueError("world URL path_prefix must end with /")
                path_keys.add(key)
    bindings, endpoints = root.get("bindings", {}), root.get("endpoints", {})
    if not isinstance(bindings, dict) or not isinstance(endpoints, dict):
        raise ValueError("invalid world bindings")
    for binding, service in bindings.items():
        if (
            not isinstance(binding, str)
            or not re.fullmatch(r"[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)+", binding)
            or binding == "llm.base_url"
            or binding.startswith("providers.")
            or not isinstance(service, str)
            or service not in endpoints
        ):
            raise ValueError("invalid world service binding")
    if set(bindings.values()) != set(endpoints):
        raise ValueError("unbound world service")
    for service, rows in endpoints.items():
        if not isinstance(service, str) or not service or not isinstance(rows, list):
            raise ValueError("invalid world service")
        for item in rows:
            row = _object(
                item, {"method", "path"},
                {"method", "path", "match"} | _ROW_RESULTS,
            )
            if not isinstance(row["method"], str) or not re.fullmatch(r"[A-Z]+", row["method"]):
                raise ValueError("invalid world method")
            if not _valid_path(row["path"]):
                raise ValueError("invalid world path")
            if "match" in row and not isinstance(row["match"], dict):
                raise ValueError("invalid world match")
            _validate_result(row)


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return bool(left == right)
    return type(left) is type(right) and bool(left == right)


def _subset(match: Any, body: Any) -> bool:
    """Whether the JSON value `match` is a subset of `body`."""
    if isinstance(match, dict):
        return isinstance(body, dict) and all(
            key in body and _subset(value, body[key]) for key, value in match.items()
        )
    if isinstance(match, list):
        return isinstance(body, list) and len(match) == len(body) and all(
            _subset(left, right) for left, right in zip(match, body, strict=True)
        )
    return _json_equal(match, body)


class WorldPlayback:
    """One opening of a request-aware world, with that opening's request log."""

    def __init__(self, data: dict[str, Any], outside: Outside | None = None) -> None:
        self.bindings: dict[str, str] = dict(data["bindings"])
        self._endpoints = data["endpoints"]
        self.url_world = UrlWorld(data.get("urls"), outside)
        self.request_log: list[dict[str, Any]] = []
        self.environment: IsolatedServices | None = None

    def bind(self, environment: IsolatedServices) -> None:
        """The one environment this playback reports refused requests to."""
        if self.environment is not None:
            raise RuntimeError("a world playback serves one environment")
        self.environment = environment

    def check(self) -> None:
        """Nothing: world rows are reusable and none needs to be reached."""

    @property
    def unavailable_hits(self) -> tuple[UnavailableHit, ...]:
        """Declared responses whose historical input was unavailable on this opening."""
        return tuple(self.environment.unavailable_hits) if self.environment else ()

    def applications(
        self, *, before: Callable[[str, web.Application], None] | None = None
    ) -> dict[str, web.Application]:
        """The world's catch-all app per binding, with caller routes first."""
        apps = {}
        for binding, name in self.bindings.items():
            app = web.Application(middlewares=[self._logging(binding)])
            if before is not None:
                before(name, app)
            app.router.add_route("*", "/{tail:.*}", self._handler(name, self._endpoints[name]))
            apps[binding] = app
        return apps

    def _logging(self, binding: str) -> Any:
        @web.middleware
        async def log(request: web.Request, handler: Any) -> web.StreamResponse:
            entry = {
                "binding": binding,
                "method": request.method,
                "path": request.raw_path,
                "body_keys": [],
            }
            self.request_log.append(entry)
            request[_ENTRY] = entry
            return await handler(request)

        return log

    async def _body(self, request: web.Request) -> Any:
        try:
            return await request.json()
        except (ValueError, UnicodeDecodeError):
            return None

    def _handler(self, service: str, rows: list[dict[str, Any]]) -> Any:
        async def handle(request: web.Request) -> web.StreamResponse:
            body = await self._body(request)
            if isinstance(body, dict):  # a caller's own route reads its body itself
                request[_ENTRY]["body_keys"] = sorted(body)
            row = next(
                (
                    row for row in rows
                    if request.method == row["method"]
                    and request.raw_path == row["path"]
                    and ("match" not in row or _subset(row["match"], body))
                ),
                None,
            )
            environment = self.environment
            if environment is None:
                raise RuntimeError("world playback unbound")
            if row is None:
                environment.unrecorded_response(service, request)
                return web.Response(status=500, text="external response not recorded")
            if "unavailable" in row:
                environment.unavailable_response(
                    service=service, method=request.method, path=request.raw_path,
                    reason=row["unavailable"])
                return web.Response(status=503, text="external response unavailable")
            if "outage" in row:
                return web.Response(status=row["outage"])
            response = row["response"]
            headers = response.get("headers", {})
            if "base64" in response:
                return web.Response(
                    body=decode_base64_body(response["base64"]),
                    status=response["status"], headers=headers,
                )
            if "chunks" in response:
                stream = web.StreamResponse(status=response["status"], headers=headers)
                stream.headers.setdefault("Content-Type", "text/event-stream")
                await stream.prepare(request)
                for chunk in response["chunks"]:
                    await stream.write(
                        f"data: {json.dumps(chunk, separators=(',', ':'))}\n\n".encode()
                    )
                await stream.write(b"data: [DONE]\n\n")
                return stream
            if "json" in response:
                result = web.Response(
                    body=json.dumps(response["json"]).replace(
                        "${service_origin}", str(request.url.origin())
                    ).encode(),
                    status=response["status"], headers=headers,
                )
                result.headers.setdefault("Content-Type", "application/json")
                return result
            if "text" in response:
                return web.Response(
                    text=response["text"].replace("${service_origin}", str(request.url.origin())),
                    status=response["status"], headers=headers,
                )
            return web.Response(status=response["status"], headers=headers)

        return handle


class CaseWorld:
    """A validated order-free world plan, reusable for independent cases."""

    def __init__(self, data: dict[str, Any], outside: Outside | None = None) -> None:
        _validate(data)
        self._outside = outside
        self._data = json.loads(json.dumps({"bindings": {}, "endpoints": {}} | data,
                                           allow_nan=False))
        #: The current playback's log. A plan serves one case opening at a time;
        #: the playback object itself carries the same list for that opening.
        self.request_log: list[dict[str, Any]] = []

    @property
    def bindings(self) -> dict[str, str]:
        """The declared config-path -> service-name map."""
        return dict(self._data["bindings"])

    def playback(self) -> WorldPlayback:
        """One open of this world: its apps, bindings and request log."""
        return WorldPlayback(self._data, self._outside)

    @asynccontextmanager
    async def open(self, database_url: str, redis: bool = False) -> AsyncIterator[IsolatedServices]:
        playback = self.playback()
        self.request_log = playback.request_log
        environment = IsolatedServices(
            database_url=database_url,
            redis=redis,
            applications=playback.applications(),
            url_world=playback.url_world,
            promote_denials=True,
        )
        playback.bind(environment)
        async with environment as env:
            env.world = playback
            yield env
