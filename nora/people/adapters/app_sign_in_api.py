"""The sign-in step an app's own server calls where Discord shows the app: `POST /v1/sign-in/app`
(`docs/design/web/sign-in.md`, «Inside Discord»)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import SignInStepName
from nora.domain.authentication import AppRequest, SignedNote
from nora.domain.managed import OutcomeStatus
from nora.people.app.app_sign_in import AppSignIn
from nora.web.v1 import SignInStep, SignInStepResult


class AppSignInRequest(BaseModel):
    """The request the app would have sent a browser to the issuer with, and the headers Discord
    put on the request it passed to the app."""

    model_config = ConfigDict(extra="forbid", strict=True)

    client_id: Annotated[str, Field(min_length=1, max_length=64)]
    redirect_uri: Annotated[str, Field(min_length=1, max_length=2048)]
    scope: Literal["openid"]
    nonce: Annotated[str, Field(pattern=r"^[\x21-\x7e]{8,256}$")] = Field(
        description="Comes back in the ID token. The issuer takes none under 8 characters.")
    code_challenge: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]
    code_challenge_method: Literal["S256"]
    payload: Annotated[str, Field(max_length=2048)] = Field(
        description="`X-Discord-Proxy-Payload`, as it came.")
    signature: Annotated[str, Field(max_length=128)] = Field(
        description="`X-Signature-Ed25519`, as it came.")
    timestamp: Annotated[str, Field(max_length=32)] = Field(
        description="`X-Signature-Timestamp`, as it came.")


class AppSignInResponse(BaseModel):
    code: str = Field(
        description="The authorization code, which the app exchanges at the issuer with its "
        "verifier and the same `redirect_uri`, as after a sign-in in the browser.")


def app_sign_in_steps(sign_in: AppSignIn | None) -> tuple[SignInStep[Any, Any], ...]:
    """Declare the one step. It answers an app's server and never a browser. Without an issuer there
    is no app, and it refuses as for any it does not know."""

    async def _code(req: AppSignInRequest) -> SignInStepResult:
        if sign_in is None:
            return SignInStepResult(status=403)
        outcome, code = await sign_in.code(
            AppRequest(client_id=req.client_id, redirect_url=req.redirect_uri, nonce=req.nonce,
                       code_challenge=req.code_challenge),
            SignedNote(req.payload, req.signature, req.timestamp))
        if code is not None and outcome.status is OutcomeStatus.COMPLETE:
            return SignInStepResult(status=200, payload=AppSignInResponse(code=code))
        return SignInStepResult(status=403 if outcome.status is OutcomeStatus.DENIED else 503)

    return (SignInStep(
        SignInStepName.APP, AppSignInRequest, AppSignInResponse, 200, _code, from_server=True,
        summary="Sign somebody in to an app that Discord shows, by the note Discord signed."),)
