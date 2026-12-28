"""The sign-in steps of the set-up link: `POST /v1/sign-in/set-up`, `set-up-passkey` and
`set-up-session` (docs/design/system/connections.md «Set-up from nothing»). A link that is
wrong, used, old, replaced or not wanted any more is refused in one word by each."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nora.domain.api import SignInStepName
from nora.domain.managed import Outcome, OutcomeStatus
from nora.people.adapters.proofs_api import Ceremony, PasskeyCreation
from nora.people.adapters.sign_in_api import SignInSessionResponse
from nora.people.app.set_up import ANOTHER_WAS_FIRST, PASSKEY_REFUSED, SetUp
from nora.web.v1 import SignInStep, SignInStepResult


class _WithTheLink(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    secret: Annotated[str, Field(
        min_length=1, max_length=128, repr=False,
        description="What stands behind the `#` of the link. It is sent in this body alone.")]


class SetUpRequest(_WithTheLink):
    """Asks whether the link still opens something, which uses nothing up."""


class SetUpResponse(BaseModel):
    name: str = Field(description="What this Nora is called.")


class SetUpPasskeyRequest(_WithTheLink):
    """Begins a passkey for whoever will look after her."""

    name: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$",
    )] = Field(description="What they are called.")


class SetUpPasskeyResponse(BaseModel):
    ceremony: str
    options: dict[str, Any] = Field(
        description="WebAuthn's creation options in its own JSON form, for "
        "`PublicKeyCredential.parseCreationOptionsFromJSON`.")


class SetUpSessionRequest(_WithTheLink):
    """The passkey that was made. Where no answer came, the same is sent again; a 401 may then mean
    that it went through before, and whoever sent it signs in with that passkey."""

    ceremony: Ceremony
    credential: PasskeyCreation = Field(repr=False)


def _status(outcome: Outcome) -> SignInStepResult:
    if outcome.status is not OutcomeStatus.DENIED:
        return SignInStepResult(status=503)
    if outcome.detail == PASSKEY_REFUSED:
        return SignInStepResult(status=403)
    return SignInStepResult(status=409 if outcome.detail == ANOTHER_WAS_FIRST else 401)


def set_up_steps(set_up: SetUp) -> tuple[SignInStep[Any, Any], ...]:
    """Declare the three. They are there always, and refuse once somebody looks after her."""

    async def _opens(req: SetUpRequest) -> SignInStepResult:
        outcome = await set_up.opens(req.secret)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return _status(outcome)
        return SignInStepResult(status=200, payload=SetUpResponse(name=set_up.name))

    async def _begin(req: SetUpPasskeyRequest) -> SignInStepResult:
        outcome, made = await set_up.begin(req.secret, name=req.name)
        if made is None or made.options is None:
            return _status(outcome)
        return SignInStepResult(status=200, payload=SetUpPasskeyResponse(
            ceremony=made.id, options=dict(made.options)))

    async def _finish(req: SetUpSessionRequest) -> SignInStepResult:
        outcome, opened = await set_up.finish(
            req.secret, ceremony=req.ceremony, created=req.credential.model_dump())
        if opened is None:
            return _status(outcome)
        return SignInStepResult(
            status=200, payload=SignInSessionResponse(expires_at=opened.session.expires_at),
            session_token=opened.token, session_expires_at=opened.session.expires_at)

    return (
        SignInStep(SignInStepName.SET_UP, SetUpRequest, SetUpResponse, 200, _opens,
                   summary="Tell whether a set-up link still opens something."),
        SignInStep(SignInStepName.SET_UP_PASSKEY, SetUpPasskeyRequest, SetUpPasskeyResponse,
                   200, _begin,
                   summary="Begin the passkey of the first person, with the set-up link."),
        SignInStep(SignInStepName.SET_UP_SESSION, SetUpSessionRequest, SignInSessionResponse,
                   200, _finish, sets_session_cookie=True, one_first=True,
                   summary="Register the first person, who looks after Nora from then on, and "
                   "open their session."),
    )
