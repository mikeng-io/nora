"""Sign-in step declarations for `POST /v1/sign-in/code` and `POST /v1/sign-in/session`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.domain.api import SignInStepName
from nora.domain.managed import OutcomeStatus
from nora.people.app.sign_in import CodeSignIn
from nora.web.v1 import SignInStep, SignInStepResult

ChallengeId = Annotated[str, Field(min_length=1, max_length=128)]
#: A code Nora sent.
SentCode = Annotated[str, Field(min_length=1, max_length=32)]


class SignInCodeRequest(BaseModel):
    """Request body for `POST /v1/sign-in/code`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    platform: Literal["signal", "whatsapp"]
    account: Annotated[str, Field(min_length=1, max_length=256)]

    @field_validator("account")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("account must not be blank")
        return value


class SignInCodeResponse(BaseModel):
    """Response body for `POST /v1/sign-in/code` (202, whoever holds the account)."""

    challenge_id: str


class SignInSessionRequest(BaseModel):
    """Request body for `POST /v1/sign-in/session`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    challenge_id: ChallengeId
    code: SentCode

    @field_validator("challenge_id", "code")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("field must not be blank")
        return value


class SignInSessionResponse(BaseModel):
    """Response body for `POST /v1/sign-in/session` (token goes only in the cookie)."""

    expires_at: datetime


def sign_in_steps(sign_in: CodeSignIn) -> tuple[SignInStep[Any, Any], ...]:
    """Declare the two closed sign-in steps for a managed public door."""

    async def _request_code(req: SignInCodeRequest) -> SignInStepResult:
        challenge_id = await sign_in.request_code(platform=req.platform, account=req.account)
        if challenge_id is None:
            return SignInStepResult(status=503)
        return SignInStepResult(
            status=202,
            payload=SignInCodeResponse(challenge_id=challenge_id),
        )

    async def _redeem_session(req: SignInSessionRequest) -> SignInStepResult:
        outcome, opened = await sign_in.redeem(
            challenge_id=req.challenge_id,
            code=req.code,
        )
        if outcome.status is OutcomeStatus.COMPLETE and opened is not None:
            return SignInStepResult(
                status=200,
                payload=SignInSessionResponse(expires_at=opened.session.expires_at),
                session_token=opened.token,
                session_expires_at=opened.session.expires_at,
            )
        if outcome.status is OutcomeStatus.DENIED:
            return SignInStepResult(status=401)
        return SignInStepResult(status=503)

    return _declared(_request_code, _redeem_session)


def unavailable_sign_in_steps() -> tuple[SignInStep[Any, Any], ...]:
    """Declare the same two steps for a door that cannot send a code: each answers unavailable,
    so none says a code was sent when nothing was."""

    async def _unavailable(_req: BaseModel) -> SignInStepResult:
        return SignInStepResult(status=503)

    return _declared(_unavailable, _unavailable)


def _declared(
    request_code: Callable[[Any], Awaitable[SignInStepResult]],
    redeem_session: Callable[[Any], Awaitable[SignInStepResult]],
) -> tuple[SignInStep[Any, Any], ...]:
    return (
        SignInStep(
            step=SignInStepName.CODE,
            request_type=SignInCodeRequest,
            response_type=SignInCodeResponse,
            success_status=202,
            handler=request_code,
            summary="Have Nora send a sign-in code to an account on a chat platform.",
        ),
        SignInStep(
            step=SignInStepName.SESSION,
            request_type=SignInSessionRequest,
            response_type=SignInSessionResponse,
            success_status=200,
            handler=redeem_session,
            summary="Open a session with a sign-in code that Nora sent.",
            sets_session_cookie=True,
        ),
    )
