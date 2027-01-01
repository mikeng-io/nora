"""The call host as a process of its own: `python -m nora.app.call_host_process`. It carries live
calls between the public door, the main process and the speech model, and holds nothing: no
database, no person's data and no sound outlive a call here."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import aiohttp
from aiohttp import web

from nora.app.stopping import run_until_stopped
from nora.config import Config, ConfigError, load
from nora.domain.api import ContractName, PartState, ServiceRegistration
from nora.infra.google.cloud_auth import (
    GoogleCloudAuthError,
    GoogleCloudCredentials,
    load_google_cloud_credentials,
)
from nora.obs.health import serve
from nora.obs.logging import setup_logging
from nora.obs.metrics import Metrics, api_read_recorder
from nora.obs.tracing import current_trace_id
from nora.web.v1 import HealthPart, measured_health_route
from nora.web.v1.part import build_part
from nora.web.v1.services import Services

log = logging.getLogger("nora.app.call_host")

PORT = 9114
#: The one who may open a line here.
PUBLIC_DOOR = ServiceRegistration(
    name="public-door", contracts=frozenset({ContractName.VOICE}),
    collections=frozenset({"voice.calls"}))


class CallHostStartupError(Exception):
    """The call host will not start with this configuration; the message names the setting."""


class CallHostProcess:
    def __init__(self, cfg: Config, *, host: str, port: int) -> None:
        settings, values = cfg.live_call, cfg.credentials
        if not settings.enabled:
            raise CallHostStartupError("[live_call] enabled is false")
        try:
            self._services = Services(
                [(PUBLIC_DOOR, values.get(settings.door_recogniser_env, ""))])
        except ValueError as exc:
            raise CallHostStartupError(f"{settings.door_recogniser_env}: {exc}") from None
        self._google: GoogleCloudCredentials | None = None
        self._api_key = ""
        if settings.provider == "qwen":
            self._api_key = values.get(settings.api_key_env, "").strip()
            if not self._api_key:
                raise CallHostStartupError(f"{settings.api_key_env} is unset")
        else:
            try:
                google = load_google_cloud_credentials(
                    cfg.google_cloud, values, feature="live_call")
            except GoogleCloudAuthError:
                raise CallHostStartupError("[google_cloud] names no usable sign-in") from None
            if google is None:
                raise CallHostStartupError("[google_cloud] names no usable sign-in")
            self._google = google
        self._credential = values.get(settings.credential_env, "")
        if not self._credential:
            raise CallHostStartupError(f"{settings.credential_env} is unset")
        self.cfg, self._host, self._port = cfg, host, port
        self.metrics = Metrics()
        self._runner: web.AppRunner | None = None
        self._session: aiohttp.ClientSession | None = None

    async def run(self) -> None:
        self._session = aiohttp.ClientSession()
        self._runner = await serve(self._app(self._session), self._port, host=self._host)
        log.info("call host listening on port %s", self._port)
        await asyncio.Event().wait()

    async def shutdown(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
        if self._session is not None:
            await self._session.close()

    def _app(self, session: aiohttp.ClientSession) -> web.Application:
        async def measure() -> tuple[datetime, Sequence[HealthPart]]:
            if self._google is None:
                return datetime.now(UTC), ()
            # Kept until it nearly ends, so this asks Google about once an hour.
            await self._google.access_token()
            return datetime.now(UTC), (HealthPart(id="sign_in", state=PartState.OK),)

        async def well(_request: web.Request) -> web.Response:
            return web.json_response({"live": True})

        async def told(_request: web.Request) -> web.Response:
            return web.Response(text=self.metrics.render(),
                                headers={"Content-Type": "text/plain; version=0.0.4"})

        return build_part(
            services=self._services, about="The call host carries live calls between a person's "
                                           "page, Nora and the speech model.",
            health=measured_health_route(measure, source="call-host"),
            record=api_read_recorder(self.metrics), trace_id=current_trace_id,
            line=importlib.import_module("nora.calls").wire.host(
                self.cfg.live_call, credential=self._credential, google=self._google,
                api_key=self._api_key, session=session, counted=self._counted),
            root={"/live": well, "/ready": well, "/metrics": told})

    def _counted(self, reason: str, seconds: float, used: Mapping[str, int]) -> None:
        self.metrics.inc("nora_call_host_calls_total", reason=reason)
        self.metrics.inc("nora_call_host_seconds_total", seconds)
        for kind, units in used.items():
            self.metrics.inc("nora_call_host_tokens_total", units, kind=kind)


async def serve_host(config_path: Path, *, host: str, port: int) -> int:
    """Carry calls until a stop signal; refused, it opens no port and answers 1."""
    setup_logging(service="call-host", level="INFO", format="json", secrets=[])
    try:
        cfg = load(config_path, require_secrets=False, reads_settings=False)
        setup_logging(service="call-host", level=cfg.obs.logging.level,
                      format=cfg.obs.logging.format, secrets=cfg.redaction_values())
        await run_until_stopped(CallHostProcess(cfg, host=host, port=port))
    except (ConfigError, CallHostStartupError) as exc:
        log.error("call host not started: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m nora.app.call_host_process")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 -- a container's own network
    parser.add_argument("--port", type=int, default=PORT)
    given = parser.parse_args()
    raise SystemExit(asyncio.run(
        serve_host(Path(given.config), host=given.host, port=given.port)))
