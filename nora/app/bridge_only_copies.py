"""`python -m nora.app.bridge_only_copies`: before a bridge clears for the first time, count the
files that people sent and only the bridge still holds. It names none and changes nothing."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path

from nora.app.bridge_endpoints import bridge_endpoint
from nora.config import load
from nora.domain.media import placeholders_in
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_readonly_sql_engine
from nora.platform.bridge.calls import BridgeCalls, BridgeUnavailableError
from nora.platform.bridge.wire import attachment_key_ok
from nora.platform.bridged import bridge_platforms

#: Whether the bridge of a platform holds the file under a key, None while it does not say.
Holds = Callable[[str, str], Awaitable[bool | None]]


@dataclass
class Copies:
    """Of one platform's files that Nora could not store: who holds them."""

    only_bridge: set[str] = field(default_factory=set)
    nobody: int = 0
    unknown: int = 0


async def count(store: SqlBridgeStore, holds: Holds) -> dict[str, Copies]:
    """Where a message lost some of its files and not others, at most that many are counted: its
    record does not say which."""
    arrivals = [(platform, [str(one.get("platform_id") or "") for one in media],
                 len(media) - len(placeholders_in(words)))
                for platform, media, words in await store.arrivals_with_files()]
    stored = {(platform, key) for platform, keys, lost in arrivals if lost <= 0 for key in keys}
    found: dict[str, Copies] = {}
    for platform, keys, lost in arrivals:
        copies = found.setdefault(platform, Copies())
        for key in keys:
            if lost <= 0:
                break
            if (platform, key) in stored:  # the same file came another time, and was stored then
                lost -= 1
                continue
            held = await holds(platform, key) if attachment_key_ok(key) else False
            if held is None:
                copies.unknown += 1
            elif held:
                copies.only_bridge.add(key)
            else:
                continue
            lost -= 1
        copies.nobody += max(lost, 0)
    return found


async def run(config: Path) -> int:
    cfg = load(config, require_secrets=False)
    url = cfg.credentials.get(cfg.store.database_url_env, "")
    if not url:
        print(f"{cfg.store.database_url_env} is not set")
        return 1
    engine = create_readonly_sql_engine(url)
    async with AsyncExitStack() as open_calls:
        open_calls.push_async_callback(engine.dispose)
        calls = {name: await open_calls.enter_async_context(
            BridgeCalls(bridge_endpoint(cfg, name))) for name in bridge_platforms(cfg.platforms)}

        async def holds(platform: str, key: str) -> bool | None:
            if platform not in calls:
                return None
            try:
                return await calls[platform].get_file(key) is not None
            except BridgeUnavailableError:
                return None

        found = await count(SqlBridgeStore(engine), holds)
    for platform, copies in sorted(found.items()):
        print(f"{platform}: {len(copies.only_bridge)} files that only its bridge holds, "
              f"{copies.nobody} that neither it nor Nora holds, {copies.unknown} it did not say")
    if not found:
        print("no arrival had a file")
    return 1 if any(copies.unknown for copies in found.values()) else 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m nora.app.bridge_only_copies")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    raise SystemExit(asyncio.run(run(parser.parse_args().config)))


if __name__ == "__main__":
    main()
