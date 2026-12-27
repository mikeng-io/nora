#!/usr/bin/env python3
"""Compose and run the publisher of allowed rooms, for one platform or, with `--all`, for every one
in one process, where a platform's own trouble denies that platform alone. `nora.platform` may read
neither config nor policy, so this root hands them in; secret.toml is never opened. Modes, settings
and addresses are in README.md beside this file."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import logging
import os
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

from nora import config
from nora.app.stopping import until_stopped
from nora.engagement.stages.indicate import ACK
from nora.infra.sql.engine import create_readonly_sql_engine
from nora.obs.logging import setup_logging
from nora.obs.metrics import Metrics
from nora.people import ManagedSenders, ory_session
from nora.platform.bridge.calls import held_twice
from nora.platform.bridge.grants import ReadSenders
from nora.platform.bridge.projection import (
    DEFAULT_PROJECTION_DIR,
    ENV_ACCOUNT_KEY,
    ENV_BASE_URL,
    ENV_HEALTH_PORT,
    ENV_PLATFORM,
    ENV_PROJECTION_DIR,
    PLATFORMS,
    ProjectionPublisher,
    run_fleet,
)

#: Managed identity only: the address of the role that reads the account bindings.
ENV_ACCESS_DATABASE_URL = "NORA_ACCESS_DATABASE_URL"

log = logging.getLogger("nora.bridge.projection")


def _platform_env(platform: str, suffix: str) -> str | None:
    """`<PLATFORM>_BRIDGE_<SUFFIX>` — the per-platform env family compose sets."""
    return os.environ.get(f"{platform.upper()}_BRIDGE_{suffix}") or None


def _bridge(platform: str, *, known: bool = True) -> dict[str, str]:
    """Where the platform's bridge is asked, if the deployment says, and by what credential."""
    credential = _platform_env(platform, "PROJECTION_CREDENTIAL") or ""
    if known and not credential:
        log.warning("%s_BRIDGE_PROJECTION_CREDENTIAL is not set: the %s bridge is not asked",
                    platform.upper(), platform)
    return {"bridge_url": _platform_env(platform, "BASE_URL") or os.environ.get(ENV_BASE_URL) or "",
            "credential": credential}


def _secrets() -> list[str]:
    """What the log redactor must catch."""
    return [value for p in PLATFORMS if (value := _platform_env(p, "PROJECTION_CREDENTIAL"))]


def _load(path: Path) -> Any:
    """The file's settings: this process has no database, and reads none that may be held there."""
    return config.load(path, require_secrets=False, reads_settings=False)


def _boot_config(path: Path) -> Any:
    """The settings as they load now; None leaves it to each publisher's own later load."""
    try:
        return _load(path)
    except Exception:  # noqa: BLE001 — the publishers' own load reports honestly
        return None


def _managed_senders() -> ManagedSenders | None:
    """The reader of the managed grants, over the database role that may only look at them."""
    if not (url := os.environ.get(ENV_ACCESS_DATABASE_URL)):
        return None
    return ManagedSenders(create_readonly_sql_engine(url), os.environ, ory_session)


def _read_senders(senders: ManagedSenders | None) -> ReadSenders | None:
    if senders is None:
        return None
    return lambda cfg, policy, platform: senders.read(cfg.identity.managed, policy, platform)


async def _closing(running: Awaitable[None], senders: ManagedSenders | None) -> None:
    try:
        await running
    finally:
        if senders is not None:
            await senders.close()


def _fleet_publishers(
    cfg: Any, *, config_path: Path, out_dir: Path, metrics: Metrics,
    read_senders: ReadSenders | None = None,
) -> list[ProjectionPublisher]:
    """One publisher per platform; a platform's missing leg denies itself only."""
    publishers = []
    for platform in PLATFORMS:
        platform_cfg = getattr(cfg.platforms, platform, None) if cfg else None
        enabled = platform_cfg.enabled if platform_cfg is not None else True
        key = _platform_env(platform, "ACCOUNT_KEY") or os.environ.get(ENV_ACCOUNT_KEY)
        if not key:
            # Enabled with no env leg: a sentinel that mismatches every real
            # configured leg, so the tick publishes the deny artifact and
            # reports key_mismatch — fail closed, never a guessed grant. A
            # disabled platform needs no credential; its configured leg (or a
            # placeholder) rides the enabled:false artifact for provenance.
            key = ("unset" if enabled
                   else getattr(platform_cfg, "account_key", "") or "disabled")
        build = functools.partial(
            ProjectionPublisher, platform=platform, config_path=config_path,
            out_dir=out_dir,
            config_loader=_load,
            ack_emoji=ACK, metrics=metrics, read_senders=read_senders,
            **_bridge(platform, known=enabled),
        )
        try:
            publishers.append(build(account_key=key))
        except ValueError:
            # A malformed leg (env or config) must not crash the fleet: publish
            # the platform's deny artifact under a guaranteed-mismatch sentinel.
            publishers.append(build(account_key="unset"))
    return publishers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bridge-projection")
    parser.add_argument(
        "--platform", choices=PLATFORMS,
        default=os.environ.get(ENV_PLATFORM) or None,
        help="bridge platform this projection serves (env: NORA_BRIDGE_PLATFORM)",
    )
    parser.add_argument(
        "--all", action="store_true",
        help="host every platform's publisher in one process with one shared "
        "health surface (per-platform legs: <PLATFORM>_BRIDGE_ACCOUNT_KEY)",
    )
    parser.add_argument(
        "--config", default="config.toml",
        help="path to config.toml (policy/identity files resolve from it)",
    )
    parser.add_argument(
        "--projection-dir",
        default=os.environ.get(ENV_PROJECTION_DIR, DEFAULT_PROJECTION_DIR),
        help="directory holding {platform}.json (env: NORA_BRIDGE_PROJECTION_DIR)",
    )
    parser.add_argument(
        "--bridge-url", default=None,
        help="single mode only: the bridge's address (env: NORA_BRIDGE_BASE_URL; "
        "fallback: the platform's configured base_url).",
    )
    parser.add_argument(
        "--health-port", type=int,
        default=int(os.environ.get(ENV_HEALTH_PORT, "0")),
        help="optional /health + /live + /metrics port (env: NORA_BRIDGE_PROJECTION_PORT)",
    )
    return parser


def _single(args: argparse.Namespace) -> int:
    """The original one-platform shape — explicit env leg or rc=2."""
    if args.platform is None:
        log.error("--platform (or NORA_BRIDGE_PLATFORM) is required")
        return 2
    account_key = (
        _platform_env(args.platform, "ACCOUNT_KEY")
        or os.environ.get(ENV_ACCOUNT_KEY, "")
    )
    if not account_key.strip():
        # The account leg is authoritative and opaque — required by the stream
        # name and the app's reader; there is nothing honest to publish
        # without it, so refuse rather than write a guessed leg.
        log.error("%s is required and must be non-empty", ENV_ACCOUNT_KEY)
        return 2
    setup_logging(
        service="bridge-projection", level="INFO", format="json",
        secrets=[*_secrets(), account_key],
    )
    senders = _managed_senders()
    try:
        publisher = ProjectionPublisher(
            platform=args.platform, config_path=Path(args.config),
            out_dir=Path(args.projection_dir), account_key=account_key,
            config_loader=_load,
            ack_emoji=ACK, read_senders=_read_senders(senders),
            **{**_bridge(args.platform), **({"bridge_url": args.bridge_url}
                                            if args.bridge_url else {})},
        )
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    log.info(
        "bridge projection publisher starting: platform=%s dir=%s",
        args.platform, args.projection_dir,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(until_stopped(
            _closing(publisher.run(health_port=args.health_port), senders)))
    return 0


def _all(args: argparse.Namespace) -> int:
    """One process, every platform: each leg's failure denies only itself."""
    setup_logging(service="bridge-projection", level="INFO", format="json", secrets=_secrets())
    metrics = Metrics()
    cfg = _boot_config(Path(args.config))
    senders = _managed_senders()
    publishers = _fleet_publishers(
        cfg, config_path=Path(args.config),
        out_dir=Path(args.projection_dir), metrics=metrics,
        read_senders=_read_senders(senders),
    )
    log.info(
        "bridge projection fleet starting: platforms=%s dir=%s",
        [p.platform for p in publishers], args.projection_dir,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(until_stopped(_closing(run_fleet(
            publishers, health_port=args.health_port, metrics=metrics), senders)))
    return 0


def main() -> int:
    args = build_parser().parse_args()
    setup_logging(service="bridge-projection", level="INFO", format="json", secrets=[])
    if shared := held_twice(
            (f"{p.upper()}_BRIDGE_PROJECTION_CREDENTIAL",
             _platform_env(p, "PROJECTION_CREDENTIAL") or "") for p in PLATFORMS):
        log.error("%s hold one credential: each bridge needs its own", ", ".join(shared))
        return 2
    if args.all:
        return _all(args)
    return _single(args)


if __name__ == "__main__":
    raise SystemExit(main())
