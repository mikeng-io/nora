"""Call the Telegram Bot API without ever letting the bot token leave this module.

The token is in the request path and aiohttp quotes that URL in its exceptions, so every
failure becomes a typed error naming only the method and Telegram's code. It is raised
outside the handler, so no `__context__` keeps the original; no client tracing is attached."""

from __future__ import annotations

from typing import Any

import aiohttp

DEFAULT_BASE_URL = "https://api.telegram.org"


class BotApiError(Exception):
    """A Bot API call that did not return a result. Its text names the method only."""

    def __init__(self, method: str, detail: str) -> None:
        super().__init__(f"telegram {method}: {detail}")
        self.method = method


class BotApiRefusedError(BotApiError):
    """Telegram answered `ok: false`: the request was read and refused."""

    def __init__(self, method: str, code: int, retry_after: float | None = None,
                 description: str = "") -> None:
        super().__init__(method, f"refused with {code}")
        self.code = code
        self.retry_after = retry_after
        # Telegram's own sentence, kept for classification and never logged.
        self.description = description


class BotApiUnreachableError(BotApiError):
    """The request never reached Telegram: no connection was made."""

    def __init__(self, method: str) -> None:
        super().__init__(method, "unreachable")


class BotApiUncertainError(BotApiError):
    """The request may have reached Telegram and its answer was lost."""

    def __init__(self, method: str) -> None:
        super().__init__(method, "answer lost")


class BotApi:
    """One bot's Bot API session. `call` returns `result` or raises a `BotApiError`."""

    def __init__(self, token: str, *, base_url: str = DEFAULT_BASE_URL) -> None:
        self.__token = token
        self._base_url = base_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None

    def __repr__(self) -> str:
        return f"BotApi(base_url={self._base_url!r})"

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def call(self, method: str, params: dict[str, Any] | None = None, *,
                   timeout: float = 30.0) -> Any:  # noqa: ASYNC109 -- per-call budget
        session = self._session
        if session is None or session.closed:
            session = self._session = aiohttp.ClientSession()
        url = f"{self._base_url}/bot{self.__token}/{method}"
        budget = aiohttp.ClientTimeout(total=timeout, connect=min(timeout, 10.0))
        failure: BotApiError | None = None
        body: Any = None
        try:
            async with session.post(  # the token is in the address, and goes to no other
                    url, json=params or {}, timeout=budget, allow_redirects=False) as resp:
                body = await resp.json(content_type=None)
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
            failure = BotApiUnreachableError(method)
        except (TimeoutError, aiohttp.ClientError, ValueError):
            # Sent, or possibly sent: the server may have acted on it.
            failure = BotApiUncertainError(method)
        if failure is not None:
            # Raised outside the handler so no `__context__` keeps the URL-quoting original.
            raise failure
        if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
            raise BotApiUncertainError(method)
        if body["ok"]:
            return body.get("result")
        code = body.get("error_code")
        parameters = body.get("parameters")
        retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
        raise BotApiRefusedError(
            method, code if isinstance(code, int) else 0,
            float(retry_after) if isinstance(retry_after, int | float) else None,
            str(body.get("description") or ""))
