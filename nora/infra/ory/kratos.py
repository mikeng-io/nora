"""The pinned Kratos v26.2.0 admin surface Nora uses (`identity.md`).

Kratos owns identity lifecycle (`state` gates sessions); Nora's store owns platform accounts.
Traits are descriptive only (`deploy/ory/kratos/identity.schema.json`), never ownership evidence.
`external_id` is the correlation key: creates use canonical `person_id`, and a 409
resolves by read-back (`GET /admin/identities/by/external/{id}`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from yarl import URL

from nora.domain.authentication import SessionProof
from nora.domain.managed import (
    CheckResult,
    Outcome,
    OutcomeStatus,
    Verdict,
    check_denied,
    check_unavailable,
    complete,
    denied,
    unavailable,
    unknown_scope,
)
from nora.infra.ory.http import HttpStatus, OrySession, request

# Kratos's names for a second factor or a passkey, as a credential type and as the
# method a session records alike.
SECOND_FACTOR_METHODS = frozenset({"totp", "lookup_secret", "webauthn", "passkey"})


@dataclass(frozen=True)
class KratosIdentity:
    """The parts of a Kratos identity Nora reads: id, correlation key, state, traits, admin
    metadata, and which kinds of second factor or passkey are set up. Kratos omits `credentials`
    when there are none; read `strong` from an admin read, never a session's identity."""

    kratos_identity_id: str
    external_id: str | None
    state: str
    traits: dict[str, Any]
    metadata_admin: dict[str, Any] | None = None
    strong: frozenset[str] = frozenset()


def _parse_identity(body: Any) -> KratosIdentity | None:
    if not isinstance(body, dict):
        return None
    kratos_identity_id = body.get("id")
    state = body.get("state")
    if (not isinstance(kratos_identity_id, str) or not kratos_identity_id.strip()
            or not isinstance(state, str) or state not in {"active", "inactive"}):
        return None
    traits = body.get("traits")
    external_id = body.get("external_id")
    metadata_admin = body.get("metadata_admin")
    credentials = body.get("credentials")
    if not isinstance(traits, dict) or (
        external_id is not None and not isinstance(external_id, str)
    ) or (
        metadata_admin is not None and not isinstance(metadata_admin, dict)
    ) or (
        credentials is not None and not isinstance(credentials, dict)
    ):
        return None
    return KratosIdentity(
        kratos_identity_id=kratos_identity_id,
        external_id=external_id if isinstance(external_id, str) else None,
        state=state,
        traits=traits,
        metadata_admin=metadata_admin if isinstance(metadata_admin, dict) else None,
        strong=SECOND_FACTOR_METHODS & set(credentials or {}),
    )


@dataclass(frozen=True)
class KratosSession:
    """The parts of a Kratos session Nora reads — id, active state, timestamps,
    methods and identity. Device details, addresses and tokens are omitted."""

    session_id: str
    active: bool
    authenticated_at: datetime
    expires_at: datetime
    methods: tuple[str, ...]
    identity: KratosIdentity
    proofs: tuple[SessionProof, ...] = ()


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _parse_methods(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        return None
    methods: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            return None
        method = entry.get("method")
        if not isinstance(method, str) or not method.strip():
            return None
        methods.append(method)
    return tuple(methods)


# A method without a readable completion time makes the session unreadable, never skipped.
def _parse_proofs(raw: Any) -> tuple[SessionProof, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        return None
    proofs: list[SessionProof] = []
    for entry in raw:
        completed_at = _parse_timestamp(entry.get("completed_at")) if isinstance(
            entry, dict) else None
        if completed_at is None:
            return None
        proofs.append(SessionProof(
            completed_at=completed_at,
            second_factor=entry.get("method") in SECOND_FACTOR_METHODS,
        ))
    return tuple(proofs)


def _parse_session(body: Any) -> KratosSession | None:
    if not isinstance(body, dict):
        return None
    session_id = body.get("id")
    active = body.get("active")
    if (
        not isinstance(session_id, str)
        or not session_id.strip()
        or not isinstance(active, bool)
    ):
        return None
    authenticated_at = _parse_timestamp(body.get("authenticated_at"))
    expires_at = _parse_timestamp(body.get("expires_at"))
    methods = _parse_methods(body.get("authentication_methods"))
    proofs = _parse_proofs(body.get("authentication_methods"))
    identity = _parse_identity(body.get("identity"))
    if (
        authenticated_at is None
        or expires_at is None
        or methods is None
        or proofs is None
        or identity is None
    ):
        return None
    return KratosSession(
        session_id=session_id,
        active=active,
        authenticated_at=authenticated_at,
        expires_at=expires_at,
        methods=methods,
        identity=identity,
        proofs=proofs,
    )


@dataclass(frozen=True)
class KratosRecoveryCode:
    """One short-lived recovery flow and code issued by Kratos admin (omitted from repr)."""

    flow_id: str = field(repr=False)
    code: str = field(repr=False)


def _valid_token_text(value: str) -> bool:
    return bool(value and value.strip()) and not any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value
    )


def _parse_recovery_code(body: Any) -> KratosRecoveryCode | None:
    if not isinstance(body, dict):
        return None
    link = body.get("recovery_link")
    code = body.get("recovery_code")
    if not isinstance(link, str) or not isinstance(code, str) or not _valid_token_text(code):
        return None
    flows = parse_qs(urlsplit(link).query).get("flow")
    if not flows or len(flows) != 1 or not _valid_token_text(flows[0]):
        return None
    return KratosRecoveryCode(flow_id=flows[0], code=code)


def _parse_session_token(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    transitions = body.get("continue_with")
    if not isinstance(transitions, list):
        return None
    for entry in transitions:
        if isinstance(entry, dict) and entry.get("action") == "set_ory_session_token":
            token = entry.get("ory_session_token")
            if isinstance(token, str) and _valid_token_text(token):
                return token
            return None
    return None


def _state(identity: KratosIdentity) -> CheckResult:
    if identity.state == "active":
        return CheckResult(Verdict.ALLOWED)
    return check_denied(f"state:{identity.state}")


def _path(base: str, *segments: str) -> URL:
    url = URL(base)
    encoded = "/".join(quote(segment, safe="").replace(".", "%2E") for segment in segments)
    return url.with_path(url.raw_path.rstrip("/") + "/" + encoded, encoded=True)


@dataclass(frozen=True)
class KratosClient:
    """Admin API calls on the private admin listener — creation keyed by
    `external_id`, state, session teardown. Every transport failure is an
    `Outcome`/`CheckResult` value; nothing here raises for a remote answer.
    """

    session: OrySession
    admin_url: str
    timeout_seconds: float = 5.0
    api_key: str | None = None
    schema_id: str = "nora_identity"

    async def create_identity(
        self, *, external_id: str, traits: dict[str, Any],
        metadata_admin: dict[str, Any] | None = None, active: bool = True,
    ) -> tuple[Outcome, KratosIdentity | None]:
        """Report creation conflicts for caller read-back. Include administrative metadata at
        creation because holder-editable traits cannot establish it.
        """
        body: dict[str, Any] = {
            "schema_id": self.schema_id,
            "traits": traits,
            "external_id": external_id,
            "state": "active" if active else "inactive",
        }
        if metadata_admin is not None:
            body["metadata_admin"] = metadata_admin
        result = await request(
            self.session,
            "POST",
            f"{self.admin_url}/admin/identities",
            json_body=body,
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={201: HttpStatus.OK, 409: HttpStatus.CONFLICT},
        )
        if result.status is HttpStatus.OK:
            identity = _parse_identity(result.body)
            if identity is None or identity.external_id != external_id:
                return unavailable("malformed-body"), None
            return complete(), identity
        if result.status is HttpStatus.CONFLICT:
            return denied("external-id-conflict"), None
        return unavailable(result.detail), None

    async def get_identity(self, kratos_identity_id: str) -> tuple[Outcome, KratosIdentity | None]:
        """`GET /admin/identities/{id}` — `denied("absent")` on 404."""
        result = await request(
            self.session,
            "GET",
            _path(self.admin_url, "admin", "identities", kratos_identity_id),
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            identity = _parse_identity(result.body)
            if identity is None or identity.kratos_identity_id != kratos_identity_id:
                return unavailable("malformed-body"), None
            return complete(), identity
        if result.status is HttpStatus.ABSENT:
            return denied("absent"), None
        return unavailable(result.detail), None

    async def get_by_external_id(
        self, external_id: str
    ) -> tuple[Outcome, KratosIdentity | None]:
        """`GET /admin/identities/by/external/{externalID}` — the read-back
        a 409 resolves through."""
        result = await request(
            self.session,
            "GET",
            _path(self.admin_url, "admin", "identities", "by", "external", external_id),
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            identity = _parse_identity(result.body)
            if identity is None or identity.external_id != external_id:
                return unavailable("malformed-body"), None
            return complete(), identity
        if result.status is HttpStatus.ABSENT:
            return denied("absent"), None
        return unavailable(result.detail), None

    async def state_of(self, external_id: str) -> CheckResult:
        """Whether the identity is ACTIVE — `denied` for the inactive state
        (a real gate in v26.2.0) and `unknown` for absence, so a suspended
        person is never confused with a missing one."""
        outcome, identity = await self.get_by_external_id(external_id)
        if identity is None:
            if outcome.detail == "absent":
                return unknown_scope("identity-absent")
            return check_unavailable(outcome.detail)
        return _state(identity)

    async def states_of(self, people: Mapping[str, str | None]) -> dict[str, CheckResult]:
        """`state_of` each person named with the id their identity had when it was recorded: one
        `GET /admin/identities?ids=…` for all. Whoever it does not answer for is asked alone."""
        known = {kratos_id: person for person, kratos_id in people.items() if kratos_id}
        found: dict[str, CheckResult] = {}
        if len(known) > 1:  # ponytail: the service takes 500 ids at most; more fail and ask alone
            result = await request(
                self.session, "GET",
                _path(self.admin_url, "admin", "identities").with_query(
                    [("ids", kratos_id) for kratos_id in sorted(known)]),
                api_key=self.api_key, timeout_seconds=self.timeout_seconds,
                expected={200: HttpStatus.OK})
            listed = result.body if result.status is HttpStatus.OK else ()
            for identity in map(_parse_identity, listed if isinstance(listed, list) else ()):
                # Only one that still answers to this very person says anything about them.
                if identity is not None and identity.external_id is not None and known.get(
                        identity.kratos_identity_id) == identity.external_id:
                    found[identity.external_id] = _state(identity)
        left = [person for person in people if person not in found]
        found.update(zip(left, await asyncio.gather(*map(self.state_of, left)), strict=True))
        return found

    async def set_state(self, *, kratos_identity_id: str, active: bool) -> Outcome:
        """`PATCH /admin/identities/{id}` — JSON-patch `state`."""
        result = await request(
            self.session,
            "PATCH",
            _path(self.admin_url, "admin", "identities", kratos_identity_id),
            json_body=[
                {
                    "op": "replace",
                    "path": "/state",
                    "value": "active" if active else "inactive",
                }
            ],
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            identity = _parse_identity(result.body)
            if (identity is None or identity.kratos_identity_id != kratos_identity_id
                    or identity.state != ("active" if active else "inactive")):
                return unavailable("state-readback-mismatch")
            return complete()
        if result.status is HttpStatus.ABSENT:
            return denied("absent")
        return unavailable(result.detail)

    async def set_display_name(
        self, *, kratos_identity_id: str, display_name: str
    ) -> Outcome:
        """Patch only the display name to preserve credentials and unrelated traits. Confirm the
        returned name before reporting success.
        """
        return await self._set_trait(kratos_identity_id, "display_name", display_name,
                                     mismatch="display-name-readback-mismatch")

    async def set_social(self, *, kratos_identity_id: str, enabled: bool) -> Outcome:
        """Patch only the holder's `social` choice, and confirm it."""
        return await self._set_trait(kratos_identity_id, "social", enabled,
                                     mismatch="social-readback-mismatch")

    async def _set_trait(
        self, kratos_identity_id: str, trait: str, value: str | bool, *, mismatch: str,
    ) -> Outcome:
        result = await request(
            self.session,
            "PATCH",
            _path(self.admin_url, "admin", "identities", kratos_identity_id),
            json_body=[
                # `add` covers a trait never set as well as a change: RFC 6902 `add`
                # replaces an existing member.
                {"op": "add", "path": f"/traits/{trait}", "value": value}
            ],
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            identity = _parse_identity(result.body)
            if (identity is None or identity.kratos_identity_id != kratos_identity_id
                    or identity.traits.get(trait) != value):
                return unavailable(mismatch)
            return complete()
        if result.status is HttpStatus.ABSENT:
            return denied("absent")
        return unavailable(result.detail)

    async def list_sessions(
        self,
        *,
        kratos_identity_id: str,
        active: bool | None = None,
    ) -> tuple[Outcome, tuple[KratosSession, ...] | None]:
        """`GET /admin/identities/{id}/sessions` — parsed identically to `whoami`."""
        params = {"active": "true" if active else "false"} if active is not None else None
        result = await request(
            self.session,
            "GET",
            _path(self.admin_url, "admin", "identities", kratos_identity_id, "sessions"),
            params=params,
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            if not isinstance(result.body, list):
                return unavailable("malformed-body"), None
            parsed: list[KratosSession] = []
            for item in result.body:
                sess = _parse_session(item)
                if sess is None or sess.identity.kratos_identity_id != kratos_identity_id:
                    return unavailable("malformed-body"), None
                parsed.append(sess)
            return complete(), tuple(parsed)
        if result.status is HttpStatus.ABSENT:
            return denied("absent"), None
        return unavailable(result.detail), None

    async def drop_sessions(self, *, kratos_identity_id: str) -> Outcome:
        """Delete sessions; a zero-row 404 requires an empty-list read-back."""
        result = await request(
            self.session,
            "DELETE",
            _path(self.admin_url, "admin", "identities", kratos_identity_id, "sessions"),
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={204: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            return complete()
        if result.status is HttpStatus.ABSENT:
            found, identity = await self.get_identity(kratos_identity_id)
            if identity is None:
                return found
            outcome, sessions = await self.list_sessions(
                kratos_identity_id=kratos_identity_id,
            )
            if outcome.status is OutcomeStatus.COMPLETE and sessions == ():
                return complete("sessions-already-absent")
            return unavailable("session-revocation-unconfirmed")
        return unavailable(result.detail)

    async def drop_session(self, *, kratos_identity_id: str, session_id: str) -> Outcome:
        """`DELETE /admin/sessions/{id}`. A 404 is done only when the identity's active sessions
        read back without it. The id never enters a log, error, metric or trace."""
        result = await request(
            self.session,
            "DELETE",
            _path(self.admin_url, "admin", "sessions", session_id),
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={204: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            return complete()
        if result.status is HttpStatus.ABSENT:
            outcome, sessions = await self.list_sessions(
                kratos_identity_id=kratos_identity_id, active=True,
            )
            if outcome.status is OutcomeStatus.COMPLETE and sessions is not None and all(
                item.session_id != session_id for item in sessions
            ):
                return complete("session-already-ended")
            return unavailable("session-revocation-unconfirmed")
        return unavailable(result.detail)

    async def create_recovery_code(
        self, *, kratos_identity_id: str, expires_in: str = "1m",
    ) -> tuple[Outcome, KratosRecoveryCode | None]:
        """`POST /admin/recovery/code` with `flow_type: "api"`.
        The recovery code never enters a log, error, metric or trace."""
        result = await request(
            self.session,
            "POST",
            _path(self.admin_url, "admin", "recovery", "code"),
            json_body={
                "identity_id": kratos_identity_id,
                "expires_in": expires_in,
                "flow_type": "api",
            },
            api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={201: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.OK:
            parsed = _parse_recovery_code(result.body)
            if parsed is None:
                return unavailable("malformed-body"), None
            return complete(), parsed
        if result.status is HttpStatus.ABSENT:
            # A 404 from a gateway is not Kratos refusing: only a read-back of no identity is.
            found, identity = await self.get_identity(kratos_identity_id)
            if identity is None:
                return found, None
            return unavailable("recovery-code-unconfirmed"), None
        return unavailable(result.detail), None


@dataclass(frozen=True)
class KratosPublicClient:
    """Public listener client — validates, opens and ends session tokens."""

    session: OrySession
    public_url: str
    timeout_seconds: float = 5.0

    async def whoami(
        self, session_token: str
    ) -> tuple[Outcome, KratosSession | None]:
        """`GET /sessions/whoami` with `X-Session-Token`.
        401 and 403 are denied; timeouts, redirects, other statuses and malformed
        bodies are unavailable. The token never enters a log, error, metric or trace.
        """
        if not session_token or not session_token.strip() or any(
            ord(ch) < 0x20 or ord(ch) == 0x7F for ch in session_token
        ):
            return denied("invalid-token"), None
        result = await request(
            self.session,
            "GET",
            _path(self.public_url, "sessions", "whoami"),
            headers={"X-Session-Token": session_token},
            timeout_seconds=self.timeout_seconds,
            expected={
                200: HttpStatus.OK,
                401: HttpStatus.DENIED,
                403: HttpStatus.DENIED,
            },
        )
        if result.status is HttpStatus.OK:
            parsed = _parse_session(result.body)
            if parsed is None:
                return unavailable("malformed-body"), None
            if not parsed.active or parsed.identity.state != "active":
                return denied("inactive"), None
            return complete(), parsed
        if result.status is HttpStatus.DENIED:
            return denied("unauthenticated"), None
        return unavailable(result.detail), None

    async def complete_recovery_code(
        self, *, flow_id: str, code: str,
    ) -> tuple[Outcome, str | None]:
        """`POST /self-service/recovery?flow=...` with a code. 401 and 403 refuse the person.
        The code is Nora's own and moments old, so 400 or 410 is unavailable like anything else.
        Neither the recovery code nor the returned token enters a log, error, metric or trace."""
        if not _valid_token_text(flow_id) or not _valid_token_text(code):
            return denied("invalid-code"), None
        result = await request(
            self.session,
            "POST",
            _path(self.public_url, "self-service", "recovery"),
            params={"flow": flow_id},
            json_body={"method": "code", "code": code},
            timeout_seconds=self.timeout_seconds,
            expected={
                200: HttpStatus.OK,
                401: HttpStatus.DENIED,
                403: HttpStatus.DENIED,
            },
        )
        if result.status is HttpStatus.OK:
            token = _parse_session_token(result.body)
            if token is None:
                return unavailable("missing-session-token"), None
            return complete(), token
        if result.status is HttpStatus.DENIED:
            return denied("refused"), None
        return unavailable(result.detail), None

    async def logout(self, session_token: str) -> Outcome:
        """`DELETE /self-service/logout/api` with `session_token`.
        204 is complete, 401/403 is denied, anything else is unavailable.
        The token never enters a log, error, metric or trace.
        """
        if not _valid_token_text(session_token):
            return denied("invalid-token")
        result = await request(
            self.session,
            "DELETE",
            _path(self.public_url, "self-service", "logout", "api"),
            json_body={"session_token": session_token},
            timeout_seconds=self.timeout_seconds,
            expected={
                204: HttpStatus.OK,
                401: HttpStatus.DENIED,
                403: HttpStatus.DENIED,
            },
        )
        if result.status is HttpStatus.OK:
            return complete()
        if result.status is HttpStatus.DENIED:
            return denied("unauthenticated")
        return unavailable(result.detail)
