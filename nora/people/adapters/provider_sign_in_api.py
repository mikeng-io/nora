"""The sign-in steps at a platform's own page: `POST /v1/sign-in/provider` and
`POST /v1/sign-in/provider-session` (`docs/design/web/sign-in.md`)."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import SignInStepName
from nora.domain.managed import OutcomeStatus
from nora.people.adapters.sign_in_api import SignInSessionResponse
from nora.people.app.provider_sign_in import ProviderSignIn
from nora.people.domain.provider_sign_in import Provider
from nora.web.v1 import SignInStep, SignInStepResult

#: What a provider puts into an address, passed on as it came.
FromProvider = Annotated[str, Field(pattern=r"^[\x21-\x7e]{1,2048}$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProviderRequest(_Closed):
    """Begins a sign-in at a platform's own page; it names nobody."""

    provider: Provider


class ProviderResponse(BaseModel):
    ceremony: str = Field(
        description="Kept by this browser alone until the provider sends it back.")
    url: str = Field(
        description="The provider's page to send the browser to. It comes back to the portal at "
        "`/self-service/methods/oidc/callback`, with `code` and `state`, or `error`. That page "
        "takes them out of the address at once and sends no referrer.")


class ProviderSessionRequest(_Closed):
    """What the provider sent the browser back with, and the ceremony it began with."""

    provider: Provider
    ceremony: Annotated[str, Field(pattern=r"^[A-Za-z0-9.-]{1,256}$")]
    code: FromProvider
    state: FromProvider


def provider_sign_in_steps(sign_in: ProviderSignIn) -> tuple[SignInStep[Any, Any], ...]:
    """Declare both steps. A provider this installation does not offer is unavailable."""

    async def _begin(req: ProviderRequest) -> SignInStepResult:
        _, ceremony, url = await sign_in.begin(req.provider)
        if ceremony is None or url is None:
            return SignInStepResult(status=503)
        return SignInStepResult(status=200, payload=ProviderResponse(ceremony=ceremony, url=url))

    async def _finish(req: ProviderSessionRequest) -> SignInStepResult:
        outcome, opened = await sign_in.finish(
            req.provider, ceremony=req.ceremony, code=req.code, state=req.state)
        if opened is not None and outcome.status is OutcomeStatus.COMPLETE:
            return SignInStepResult(
                status=200, payload=SignInSessionResponse(expires_at=opened.session.expires_at),
                session_token=opened.token, session_expires_at=opened.session.expires_at)
        return SignInStepResult(status=401 if outcome.status is OutcomeStatus.DENIED else 503)

    return (
        SignInStep(SignInStepName.PROVIDER, ProviderRequest, ProviderResponse, 200, _begin,
                   summary="Begin a sign-in at a platform's own page."),
        SignInStep(SignInStepName.PROVIDER_SESSION, ProviderSessionRequest, SignInSessionResponse,
                   200, _finish, sets_session_cookie=True,
                   summary="Open a session with what the platform's page answered."),
    )
