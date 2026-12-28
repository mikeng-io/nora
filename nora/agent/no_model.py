"""What stands where her model would while nobody has chosen one yet: each call fails at once, as
one to a provider that is away does, and nothing leaves the process."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openai import AsyncOpenAI

#: The address of no model (`Config.endpoint`), and what is said for its key.
ADDRESS, KEY = "no-model://", "none"


def no_model_client() -> AsyncOpenAI:
    """A client that reaches nobody."""
    import httpx2
    from openai import AsyncOpenAI, DefaultAsyncHttpxClient

    class _Nowhere(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("no model is set", request=request)

    return AsyncOpenAI(
        api_key=KEY, base_url="http://no-model.invalid", max_retries=0,
        http_client=DefaultAsyncHttpxClient(transport=_Nowhere()))
