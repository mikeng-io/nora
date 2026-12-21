"""Run per-circle collection with health and metrics until cancellation. Disabled collectors exit
successfully without serving so deployment can precede enablement."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import sys
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from .. import config
from ..config import ConfigError
from ..obs.health import config_staleness, serve
from ..obs.logging import setup_logging
from ..obs.metrics import Metrics
from .composition import PresenceStartupError, open_collector

log = logging.getLogger("nora.presence.__main__")

__all__ = ["build_parser", "main"]


def _metrics_app(
    metrics: Metrics, collector: Any = None, refresh_timeout_seconds: float = 8.0,
    identity_file: str | None = None, started_at: float | None = None,
    identity_status: Any = None, directory_key: str | None = None,
) -> web.Application:
    """Keep Life360 credentials and writes here so Nora only reads stored fixes."""
    # Expose only collector metrics because this process has no adapter or record store.
    app = web.Application()

    async def metrics_endpoint(_: web.Request) -> web.Response:
        return web.Response(
            text=metrics.render(),
            headers={"Content-Type": "text/plain; version=0.0.4"},
        )

    async def health(_: web.Request) -> web.Response:
        # Report loaded circles and on-disk drift so missing fixes can be traced to stale
        # membership.
        body: dict[str, object] = {"status": "ok"}
        if collector is not None:
            body["circles"] = collector.circle_summary()
            if not collector.collection_ready(now_ms=int(time.time() * 1000)):
                body["status"] = "unavailable"
        if identity_file is not None:
            config_state = config_staleness(
                {"identity": identity_file}, started_at or 0.0
            )
            if identity_status is not None:
                config_state["identity"].update(identity_status())
            body["config"] = config_state
        return web.json_response(body, status=200 if body["status"] == "ok" else 503)

    def authorized(request: web.Request) -> bool:
        return bool(directory_key) and hmac.compare_digest(
            request.headers.get("Authorization", "").encode(),
            ("Bearer " + (directory_key or "")).encode())

    async def memberships(request: web.Request) -> web.Response:
        if not directory_key or collector is None or not collector.managed:
            return web.json_response({"status": "unavailable"}, status=503)
        if not authorized(request):
            return web.json_response({"status": "denied"}, status=403)
        try:
            from dataclasses import asdict

            return web.json_response({"circles": [asdict(row)
                for row in collector.observations(now_ms=int(time.time() * 1000))]})
        except Exception:  # noqa: BLE001 — failed inventory carries no provider identifiers
            return web.json_response({"status": "unavailable"}, status=503)

    # Internal-only refresh sends independent pings under a two-per-tag budget. A second caller
    # would need per-person cooldown and coalescing. Collector auth backoff guards against bans.
    async def refresh(request: web.Request) -> web.Response:
        if collector is not None and collector.managed and not authorized(request):
            return web.json_response({"status": "denied"}, status=403)
        person_id = request.query.get("person_id", "")
        if collector is None:
            return web.json_response({"status": "unavailable"}, status=503)
        if not person_id:
            return web.json_response({"status": "bad_request"}, status=400)
        try:
            fresh = await collector.refresh_member(
                person_id=person_id, timeout_seconds=refresh_timeout_seconds,
            )
        except Exception:  # never 500 — a broken refresh degrades to the stored fix
            log.exception("on-demand refresh failed for a person")
            return web.json_response({"status": "error"}, status=502)
        return web.json_response(
            {"status": "fresh" if fresh else "stale"}, status=200 if fresh else 408,
        )

    app.router.add_get("/metrics", metrics_endpoint)
    app.router.add_get("/health", health)
    app.router.add_post("/refresh", refresh)
    app.router.add_get("/memberships", memberships)
    # Exclude routine health and metrics polls from application HTTP coverage.
    try:
        from nora.obs.tracing import instrument_aiohttp_app

        instrument_aiohttp_app(app)
    except Exception:
        log.debug("aiohttp server tracing not installed", exc_info=True)
    return app


async def _run(config_path: Path) -> None:
    cfg = config.load(config_path, require_secrets=False)
    setup_logging(
        level=cfg.obs.logging.level,
        format=cfg.obs.logging.format,
        # Redact the username too because the email address identifies the account.
        secrets=[
            value
            for value in (
                cfg.credentials.get(cfg.presence.client_credential_env, ""),
                cfg.credentials.get(cfg.presence.username_env, ""),
                cfg.credentials.get(cfg.presence.password_env, ""),
                cfg.credentials.get(cfg.presence.auth_token_env, ""),
                cfg.credentials.get(cfg.presence.directory_key_env, ""),
                cfg.credentials.get(cfg.presence.geocode_api_key_env, ""),
                # An enabled plugin's credentials too: a geocoder token rides a query string.
                *(cfg.credentials.get(env, "") for active in cfg.active_plugins
                  for env in active.plugin.credential_envs(active.settings)),
            )
            if value
        ],
    )
    # Export errors and traces beyond local logs without making endpoint health a startup
    # dependency.
    from nora.obs.errors import setup_errors
    from nora.obs.tracing import build_sampler

    _entry = None
    try:
        from nora.infra.version import VersionManifest

        _entry = VersionManifest().current().entry
    except Exception:
        log.debug("version manifest unreadable; release stamped as empty",
                  exc_info=True)
    _release = _entry.version if _entry is not None else ""
    setup_errors(
        enabled=cfg.obs.errors.enabled, dsn_env=cfg.obs.errors.dsn_env,
        credentials=cfg.credentials, environment=cfg.obs.errors.environment,
        release=_release,
    )
    if cfg.obs.tracing.enabled:
        try:
            from nora.obs.tracing import setup_process_tracing

            setup_process_tracing(
                sampler=build_sampler(), service_name="presence",
                exporter=cfg.obs.tracing.exporter,
                endpoint=cfg.obs.tracing.endpoint,
                headers_env=cfg.obs.tracing.headers_env,
                credentials=cfg.credentials,
                service_version=_release,
                environment=cfg.obs.errors.environment,
            )
        except Exception:
            log.warning("tracing setup failed; continuing without tracing", exc_info=True)
    async with open_collector(cfg) as deps:
        runner = await serve(
            _metrics_app(
                deps.metrics, deps.collector, cfg.presence.refresh_timeout_seconds,
                identity_file=str(cfg.identity_file) if cfg.identity.backend == "file" else None,
                started_at=time.time(),
                directory_key=cfg.credentials.get(cfg.presence.directory_key_env) or None,
                identity_status=deps.identity_reload.status if deps.identity_reload else None,
            ),
            deps.metrics_port,
        )
        reload_task = (asyncio.create_task(deps.identity_reload.run())
                       if deps.identity_reload else None)
        try:
            if deps.collector is None:
                log.info("presence disabled — nothing to collect; exiting")
                return
            await deps.collector.run()
        finally:
            if reload_task is not None:
                reload_task.cancel()
                await asyncio.gather(reload_task, return_exceptions=True)
            await runner.cleanup()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nora.presence")
    parser.add_argument("--config", default="config.toml")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        asyncio.run(_run(Path(args.config)))
    except (ConfigError, PresenceStartupError) as exc:
        print(f"presence startup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
