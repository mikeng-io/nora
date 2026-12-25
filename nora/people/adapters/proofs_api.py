"""The caller's own proofs on Nora's API: the `management` `proofs` collection, and the sign-in
steps that show a passkey or a second factor (`docs/design/web/sign-in.md`)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    SignInStepName,
)
from nora.domain.authentication import OpenedSession, ProofKind
from nora.domain.managed import Outcome, OutcomeStatus
from nora.people.adapters.sign_in_api import ChallengeId, SentCode, SignInSessionResponse
from nora.people.app.proofs import OwnProof, OwnProofs
from nora.people.app.sign_in import CodeSignIn
from nora.web.v1 import CollectionRoute, SignInStep, SignInStepResult

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "people.proofs"

#: base64url without padding, as WebAuthn's own JSON writes bytes.
Bytes = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,4096}$")]
Ceremony = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,64}$")]
#: What an authenticator app shows.
AppCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _FromDevice(BaseModel):
    """What `credential.toJSON()` gives; anything more in it is not read."""

    model_config = ConfigDict(extra="ignore", strict=True)


class CreatedPasskey(_FromDevice):
    clientDataJSON: Bytes  # noqa: N815 — WebAuthn's own name
    attestationObject: Bytes  # noqa: N815


class ShownPasskey(_FromDevice):
    clientDataJSON: Bytes  # noqa: N815
    authenticatorData: Bytes  # noqa: N815
    signature: Bytes
    userHandle: Bytes  # noqa: N815


class PasskeyCreation(_FromDevice):
    """The new passkey, from `navigator.credentials.create`."""

    id: Bytes
    rawId: Bytes  # noqa: N815
    type: Literal["public-key"]
    response: CreatedPasskey


class PasskeyAssertion(_FromDevice):
    """The passkey's answer, from `navigator.credentials.get`."""

    id: Bytes
    rawId: Bytes  # noqa: N815
    type: Literal["public-key"]
    response: ShownPasskey


class ProofItem(BaseModel):
    """One strong proof of the asking person's own: a passkey, or their second factor."""

    id: str
    kind: ProofKind
    label: str | None = Field(
        description="The person's own word for it, given when it was added; else what holds the "
        "passkey, where its maker says; else null.")
    added_at: datetime
    removable: bool | None = Field(
        description="Whether `remove_proof` would take it now; null when that could not be read.")
    reason: Literal["last_proof"] | None = Field(
        description="Why it is not removable: `last_proof`, the last one of somebody who holds "
        "a management action.")


class SignInWaysRequest(_Closed):
    """Asks for nothing in particular: the answer is the same for everybody."""


class SignInWaysResponse(BaseModel):
    """The ways this installation offers, never whether anybody has set one up."""

    code_platforms: list[str] = Field(
        description="Where a sign-in code can be sent right now, by platform; empty when none can.")
    codes_unavailable: bool = Field(
        description="Whether codes are sent here, but on no platform right now.")
    passkey: bool = Field(description="Whether a passkey signs in here.")
    providers: list[str] = Field(
        description="Platforms whose own sign-in opens Nora here; empty when none does.")


class PasskeyRequest(_Closed):
    """Opens a ceremony that any passkey of this portal may answer."""


class PasskeyResponse(BaseModel):
    ceremony: str
    options: dict[str, Any] = Field(
        description="WebAuthn's request options in its own JSON form, for "
        "`PublicKeyCredential.parseRequestOptionsFromJSON`.")


class PasskeySessionRequest(_Closed):
    ceremony: Ceremony
    credential: PasskeyAssertion


class ProofByCode(_Closed):
    """With a code that the `code` step had sent to an account of the person's own."""

    kind: Literal["code"]
    challenge_id: ChallengeId
    code: SentCode


class ProofByPasskey(_Closed):
    """With a passkey of the person's own: its ceremony is one the `passkey` step opened."""

    kind: Literal["passkey"]
    ceremony: Ceremony
    credential: PasskeyAssertion


class ProofBySecondFactor(_Closed):
    """With the code their authenticator app shows. Each counts once."""

    kind: Literal["second_factor"]
    code: AppCode


class ProofByHostCode(_Closed):
    """With the code that whoever runs Nora made at the host for them. It counts once."""

    kind: Literal["host_code"]
    code: Annotated[str, Field(min_length=1, max_length=32)]


class ProofRequest(RootModel[Annotated[
    ProofByCode | ProofByPasskey | ProofBySecondFactor | ProofByHostCode,
    Field(discriminator="kind")]]):
    """One of the `steps` that a `fresh_proof_required` named."""


class ProofResponse(BaseModel):
    """The browser's own session holds the proof now: no other is opened, and the cookie stays."""

    until: datetime = Field(description="Until when it is fresh, in this session alone.")


class NewProofRequest(_Closed):
    kind: ProofKind


class NewProofResponse(BaseModel):
    """What the person's device needs. `add_proof` finishes it, naming the ceremony."""

    ceremony: str
    options: dict[str, Any] | None = Field(
        description="For a passkey: WebAuthn's creation options in its own JSON form, for "
        "`PublicKeyCredential.parseCreationOptionsFromJSON`.")
    secret: str | None = Field(
        description="For a second factor: what to type into an authenticator app.")
    qr: str | None = Field(description="The same as a picture, in a `data:` URL.")


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _item(own: OwnProof) -> ProofItem:
    proof = own.proof
    return ProofItem(id=proof.id, kind=proof.kind, label=proof.label, added_at=proof.added_at,
                     removable=own.removable, reason=own.reason)


def proofs_route(
    proofs: OwnProofs, *, clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[ProofItem]:
    """Declare `management` `proofs`: the asking person's own and nobody else's."""

    async def _read(request: ReadRequest) -> tuple[datetime, tuple[ProofItem, ...] | None]:
        observed_at = clock()
        outcome, held = await proofs.own(request.caller)
        if outcome.status is not OutcomeStatus.COMPLETE or held is None:
            return observed_at, None
        return observed_at, tuple(_item(proof) for proof in held)

    def _unavailable(observed_at: datetime) -> Read[Any]:
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False)

    async def _list(request: ReadRequest) -> Read[Page[ProofItem]]:
        observed_at, items = await _read(request)
        if items is None:
            return _unavailable(observed_at)
        return Read(
            outcome=ReadOutcome.OK, observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE,
            payload=Page(items=items, order="added_at,id", next_cursor=None, complete=True))

    async def _get(request: ReadRequest) -> Read[ProofItem]:
        observed_at, items = await _read(request)
        if items is None:
            return _unavailable(observed_at)
        found = next((item for item in items if item.id == request.item_id), None)
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
            payload=found, observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="proofs", stable_name="proofs",
        summary="List the passkeys and second factors the caller has set up.",
        item_name="passkey or second factor",
        item_type=ProofItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, item_handler=_get,
    )


def _session(found: tuple[Outcome, OpenedSession | None]) -> SignInStepResult:
    outcome, opened = found
    if opened is not None and outcome.status is OutcomeStatus.COMPLETE:
        return SignInStepResult(
            status=200, payload=SignInSessionResponse(expires_at=opened.session.expires_at),
            session_token=opened.token, session_expires_at=opened.session.expires_at)
    return SignInStepResult(status=401 if outcome.status is OutcomeStatus.DENIED else 503)


def proof_steps(
    proofs: OwnProofs, *, codes: CodeSignIn | None = None,
) -> tuple[SignInStep[Any, Any], ...]:
    """Declare the steps that show a proof. The last two are of a person already signed in, in
    the browser that is: a wrong answer there is refused, never «not signed in»."""

    async def _ways(_req: SignInWaysRequest) -> SignInStepResult:
        outcome, ceremony = await proofs.open_sign_in()
        if ceremony is None and outcome.status is not OutcomeStatus.DENIED:
            return SignInStepResult(status=503)
        sendable = () if codes is None else await codes.sendable()
        return SignInStepResult(status=200, payload=SignInWaysResponse(
            code_platforms=list(sendable),
            codes_unavailable=codes is not None and bool(codes.platforms) and not sendable,
            passkey=ceremony is not None, providers=list(proofs.providers)))

    async def _passkey(_req: PasskeyRequest) -> SignInStepResult:
        _, ceremony = await proofs.open_sign_in()
        if ceremony is None or ceremony.options is None:
            return SignInStepResult(status=503)
        return SignInStepResult(status=200, payload=PasskeyResponse(
            ceremony=ceremony.id, options=dict(ceremony.options)))

    async def _passkey_session(req: PasskeySessionRequest) -> SignInStepResult:
        return _session(await proofs.sign_in(
            ceremony=req.ceremony, assertion=req.credential.model_dump()))

    async def _proof(req: ProofRequest, caller: Caller) -> SignInStepResult:
        shown = req.root
        if isinstance(shown, ProofByPasskey):
            proved = await proofs.prove_by_passkey(
                caller, ceremony=shown.ceremony, assertion=shown.credential.model_dump())
        elif isinstance(shown, ProofBySecondFactor):
            proved = await proofs.prove_by_second_factor(caller, code=shown.code)
        elif isinstance(shown, ProofByHostCode):
            proved = await proofs.prove_by_host_code(caller, code=shown.code)
        elif codes is None:
            return SignInStepResult(status=503)
        else:
            proved = await proofs.prove_by_code(
                caller, challenge_id=shown.challenge_id, code=shown.code, codes=codes)
        if proved.until is None:
            refused = proved.outcome.status is OutcomeStatus.DENIED
            return SignInStepResult(status=403 if refused else 503, needs=proved.missing)
        return SignInStepResult(status=200, payload=ProofResponse(until=proved.until))

    async def _new_proof(req: NewProofRequest, caller: Caller) -> SignInStepResult:
        opened = await proofs.open_new(caller, kind=req.kind)
        if opened.ceremony is None:
            refused = opened.outcome.status is OutcomeStatus.DENIED
            return SignInStepResult(status=403 if refused else 503, needs=opened.missing)
        made = opened.ceremony
        return SignInStepResult(status=200, payload=NewProofResponse(
            ceremony=made.id, options=None if made.options is None else dict(made.options),
            secret=made.secret, qr=made.qr))

    return (
        SignInStep(SignInStepName.WAYS, SignInWaysRequest, SignInWaysResponse, 200, _ways,
                   summary="Tell which ways to sign in this Nora offers now."),
        SignInStep(SignInStepName.PASSKEY, PasskeyRequest, PasskeyResponse, 200, _passkey,
                   summary="Begin a sign-in with a passkey."),
        SignInStep(SignInStepName.PASSKEY_SESSION, PasskeySessionRequest, SignInSessionResponse,
                   200, _passkey_session, sets_session_cookie=True,
                   summary="Open a session with the passkey that was shown."),
        SignInStep(SignInStepName.PROOF, ProofRequest, ProofResponse, 200, _proof,
                   needs_session=True,
                   summary="Prove again who is signed in, for what needs fresh proof."),
        SignInStep(SignInStepName.NEW_PROOF, NewProofRequest, NewProofResponse, 200, _new_proof,
                   needs_session=True,
                   summary="Begin to set up a passkey or a second factor."),
    )
