"""Run analytics separately from Nora, serving health and metrics while enabled. Each tick folds the
current build to the earliest observed input frontier. Rebuild on startup if code or parameters
differ. The rebuild command switches to a fresh build and exits. Disabled analytics exits
successfully without serving."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from aiohttp import web

from .. import config
from ..config import ConfigError
from ..obs.health import serve
from ..obs.logging import setup_logging
from .composition import AnalyticsDependencies, AnalyticsStartupError, open_rollup

log = logging.getLogger("nora.analytics.__main__")

__all__ = ["build_parser", "main"]

# Wall seconds track liveness only, never Rollup rows. Age starts at first attempt until the first
# successful fold, so even a subject that always fails has a rising gauge.
_LastSuccessAt = dict[str, float]


def _metrics_app(deps: AnalyticsDependencies) -> web.Application:
    app = web.Application()

    async def metrics_endpoint(_: web.Request) -> web.Response:
        return web.Response(
            text=deps.metrics.render(),
            headers={"Content-Type": "text/plain; version=0.0.4"},
        )

    async def health(_: web.Request) -> web.Response:
        subjects: int | None
        units: int | None
        try:
            subjects, units = len(deps.subjects), len(deps.units)
        except RuntimeError:
            subjects = units = None
        return web.json_response({
            "status": "unavailable" if subjects is None else "ok",
            "subjects": subjects,
            "units": units,
            "enabled": deps.runner is not None,
            "config": deps.reload_files.status() if deps.reload_files else {},
        }, status=503 if subjects is None else 200)

    app.router.add_get("/metrics", metrics_endpoint)
    app.router.add_get("/health", health)
    return app


async def _tick(
    deps: AnalyticsDependencies, last_success: _LastSuccessAt,
    first_seen: _LastSuccessAt, *, clock: Callable[[], float] | None = None,
) -> None:
    """Recheck for an external switch; other code or parameters rebuild. Failures retry alone."""
    runner = deps.runner
    if runner is None:
        return  # `_run` only loops here once it has confirmed the runner is set
    now_s = (clock or time.time)()
    if deps.refresh_identity is not None:
        try:
            await deps.refresh_identity()
        except Exception as exc:  # noqa: BLE001 — a failed refresh must not publish stale derivations
            log.error("analytics identity unavailable (%s)", type(exc).__name__)
            for sid in first_seen:
                deps.metrics.gauge("nora_analytics_rollup_age_seconds",
                    max(0.0, now_s - last_success.get(sid, first_seen[sid])), subject=sid)
            return
    failed: set[str] = {s.subject_id for s in deps.subjects}
    try:
        through_ms = await runner.projection_time()
        if through_ms is not None:
            build_id = await runner.ensure_build(through_ms=through_ms)
            report = await runner.run(build_id=build_id, through_ms=through_ms)
            # Uncommitted folds cannot advance. Keep the sweep and its metrics available for other
            # subjects.
            failed = set(report.failed)
    except Exception:
        log.exception("analytics rollup run failed — retried next tick")
    for subject in deps.subjects:
        sid = subject.subject_id
        first_seen.setdefault(sid, now_s)
        if sid not in failed:
            last_success[sid] = now_s
        # Recompute even on failure so the gauge exposes a live daemon that stopped deriving.
        baseline = last_success.get(sid, first_seen[sid])
        deps.metrics.gauge(
            "nora_analytics_rollup_age_seconds", max(0.0, now_s - baseline), subject=sid,
        )


async def _run(config_path: Path, *, rebuild: bool = False) -> None:
    cfg = config.load(config_path, require_secrets=False)
    setup_logging(
        level=cfg.obs.logging.level,
        format=cfg.obs.logging.format, secrets=cfg.redaction_values(),
    )
    # Observability failures must not prevent startup.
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
                sampler=build_sampler(), service_name="analytics",
                exporter=cfg.obs.tracing.exporter,
                endpoint=cfg.obs.tracing.endpoint,
                headers_env=cfg.obs.tracing.headers_env,
                credentials=cfg.credentials,
                service_version=_release,
                environment=cfg.obs.errors.environment,
            )
        except Exception:
            log.warning("tracing setup failed; continuing without tracing", exc_info=True)
    async with open_rollup(cfg) as deps:
        await _run_built(deps, rebuild=rebuild)


async def _run_built(deps: AnalyticsDependencies, *, rebuild: bool = False) -> None:
    if rebuild:
        if deps.runner is None:
            log.info("analytics disabled — nothing to rebuild")
            return
        if deps.refresh_identity is not None:
            await deps.refresh_identity()
        through_ms = await deps.runner.projection_time()
        if through_ms is None:
            log.info("no rollup input has reported yet")
            return
        build_id = await deps.runner.rebuild(through_ms=through_ms)
        log.info("rebuilt the Rollup as build %d to %d and switched to it", build_id, through_ms)
        return
    runner = await serve(_metrics_app(deps), deps.metrics_port)
    reload_task = asyncio.create_task(deps.reload_files.run()) if deps.reload_files else None
    try:
        if deps.runner is None:
            log.info("analytics disabled — nothing to derive; exiting")
            return
        last_success: _LastSuccessAt = {}
        first_seen: _LastSuccessAt = {}
        while True:
            await _tick(deps, last_success, first_seen)
            await asyncio.sleep(deps.tick_seconds)
    finally:
        if reload_task is not None:
            reload_task.cancel()
            await asyncio.gather(reload_task, return_exceptions=True)
        await runner.cleanup()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nora.analytics")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument(
        "command", nargs="?", choices=("run", "rebuild"), default="run",
        help="run: the daemon (default); rebuild: build the Rollup again from "
        "the Record into a new build, switch to it, and exit",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        asyncio.run(_run(Path(args.config), rebuild=args.command == "rebuild"))
    except (ConfigError, AnalyticsStartupError) as exc:
        print(f"analytics startup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
