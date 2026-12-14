"""Require the configured Signal account for self filtering because single-account signal-cli 0.14.7
has no accounts endpoint and listAccounts works only in multi-account mode."""

from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger("nora.signal.account")


class AccountError(Exception):
    """Could not determine Nora's own account — refuse to start."""


def _extract(entry) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get("number") or entry.get("account") or ""
    return ""


async def derive_account(
    base_url: str,
    *,
    override: str = "",
    timeout: float = 5.0,  # noqa: ASYNC109 -- caller budget; asyncio.timeout is Phase 6
) -> str:
    if override:
        log.info("using the configured platforms.signal.account override")
        return override
    url = f"{base_url.rstrip('/')}/api/v1/accounts"
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session, session.get(url) as resp:
            resp.raise_for_status()
            payload = await resp.json()
    except Exception as exc:
        raise AccountError(
            f"could not read {url}: {exc}. signal-cli 0.14.7 does not serve this "
            "endpoint at all (only /api/v1/rpc, /api/v1/events, /api/v1/check) and "
            "its listAccounts RPC is multi-account-mode only — set "
            "platforms.signal.account in config.toml"
        ) from exc

    accounts = [a for a in (_extract(e) for e in (payload or [])) if a]
    if not accounts:
        raise AccountError(f"no account registered on the signal-cli daemon at {url}")
    if len(accounts) > 1:
        raise AccountError(
            f"multiple accounts on the daemon ({accounts}); "
            "set platforms.signal.account in config.toml"
        )
    log.info("derived Signal account from the daemon")
    return accounts[0]
