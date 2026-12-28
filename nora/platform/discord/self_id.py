"""Read the bot's Discord identity from the current-user endpoint. The same response yields the
display handle, which is display text only: never an identifier, alias or sender match."""

from __future__ import annotations

import aiohttp

from ...domain.identity import Identifier
from .send import DEFAULT_API_BASE


class DiscordIdentityError(Exception):
    """Retain HTTP status so credential refusal can be distinguished from unavailable or malformed
    identity data."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def render_handle(username: object, discriminator: object) -> str | None:
    """Omit the discriminator when zero signals Discord's unique username format."""
    if not isinstance(username, str) or not username.strip():
        return None
    name = username.strip()
    tag = discriminator.strip() if isinstance(discriminator, str) else ""
    if tag and tag != "0":
        return f"@{name}#{tag}"
    return f"@{name}"


async def derive_identity(
    token: str,
    *,
    base_url: str = DEFAULT_API_BASE,
    timeout: float = 5.0,  # noqa: ASYNC109 -- caller budget; asyncio.timeout is Phase 6
) -> tuple[str, frozenset[Identifier], str | None]:
    """Read the snowflake and optional display handle from one response to avoid a second call."""
    headers = {"Authorization": f"Bot {token}"}
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
        session.get(f"{base_url.rstrip('/')}/users/@me", headers=headers) as resp,
    ):
        if resp.status != 200:
            raise DiscordIdentityError(
                f"GET /users/@me returned HTTP {resp.status}", status=resp.status)
        body = await resp.json()

    user_id = body.get("id") if isinstance(body, dict) else None
    if not isinstance(user_id, str) or not user_id:
        raise DiscordIdentityError("GET /users/@me returned no usable id")

    # Only the snowflake establishes identity because the owner can rename the bot.
    identifiers = {Identifier("discord", "user_id", user_id)}
    handle = render_handle(body.get("username"), body.get("discriminator"))
    return user_id, frozenset(identifiers), handle


def is_bot(account: object) -> bool:
    """Discord's own mark, which another agent's account carries, and a webhook's."""
    return getattr(account, "bot", False) is True
