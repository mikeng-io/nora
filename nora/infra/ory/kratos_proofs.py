"""The parts of Kratos v26.2.0 that hold a person's passkeys and second factor.

Nora drives Kratos's own login and settings flows as an API client, so a browser never reaches
Kratos: it is handed WebAuthn's options and hands back what its device answered. No challenge,
code, secret, credential or session token enters a log, error, metric or trace.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from nora.domain.managed import Outcome, OutcomeStatus, complete, denied, unavailable
from nora.infra.ory.http import HttpResult, HttpStatus, OrySession, request
from nora.infra.ory.kratos import _parse_timestamp, _path, _valid_token_text

# Kratos answers these faults of what the device sent as its own (500), so only its words tell.
_DEVICE_REFUSED = ("Unable to create WebAuthn credential", "Expected WebAuthN")
#: Where an identity's admin metadata keeps what Nora knows of each proof.
_NOTES = "proofs"
_REFUSED = dict.fromkeys((400, 401, 403, 404, 410), HttpStatus.DENIED)


@dataclass(frozen=True)
class KratosPasskey:
    """One passkey as Kratos lists it: never its public key."""

    credential: str = field(repr=False)  # hex, as the settings flow names it for removal
    label: str | None
    added_at: datetime


@dataclass(frozen=True)
class KratosProofs:
    """The passkeys and the second factor one identity has set up, and
    its admin metadata, which keeps what Nora knows of them."""

    kratos_identity_id: str
    passkeys: tuple[KratosPasskey, ...]
    totp_added_at: datetime | None
    metadata_admin: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def notes(self) -> dict[str, dict[str, str]]:
        """What Nora wrote beside each proof, by its id."""
        kept = self.metadata_admin.get(_NOTES)
        return {key: {name: word for name, word in note.items() if isinstance(word, str)}
                for key, note in kept.items() if isinstance(note, Mapping)} if isinstance(
                    kept, Mapping) else {}


@dataclass(frozen=True)
class KratosFlow:
    """One flow waiting for the device: `options` is WebAuthn's own JSON for the browser, `None`
    where this Kratos offers no passkeys; the secret is there while no second factor is."""

    flow_id: str = field(repr=False)
    options: dict[str, Any] | None = field(default=None, repr=False)
    totp_secret: str | None = field(default=None, repr=False)
    totp_qr: str | None = field(default=None, repr=False)


def _hex(raw: str) -> str | None:
    """Kratos stores a credential's id as standard base64 and removes it by its hex."""
    try:
        return base64.b64decode(raw, validate=True).hex() or None
    except (binascii.Error, ValueError):
        return None


def _parse_proofs(body: Any, external_id: str) -> KratosProofs | None:
    if not isinstance(body, dict) or body.get("external_id") != external_id:
        return None
    identity, credentials = body.get("id"), body.get("credentials") or {}
    if not isinstance(identity, str) or not identity or not isinstance(credentials, dict):
        return None
    passkeys: list[KratosPasskey] = []
    if "passkey" in credentials:
        held = credentials["passkey"]
        config = held.get("config") if isinstance(held, dict) else None
        listed = config.get("credentials") if isinstance(config, dict) else None
        if not isinstance(listed, list):
            return None
        for entry in listed:
            added = _parse_timestamp(entry.get("added_at")) if isinstance(entry, dict) else None
            raw = entry.get("id") if isinstance(entry, dict) else None
            credential = _hex(raw) if isinstance(raw, str) else None
            if added is None or credential is None:
                return None
            label = entry.get("display_name")
            passkeys.append(KratosPasskey(
                credential, label if isinstance(label, str) and label.strip() else None, added))
    totp_added = None
    if "totp" in credentials:
        totp = credentials["totp"]
        totp_added = _parse_timestamp(totp.get("created_at")) if isinstance(totp, dict) else None
        if totp_added is None:
            return None
    metadata = body.get("metadata_admin")
    if metadata is not None and not isinstance(metadata, dict):
        return None
    return KratosProofs(identity, tuple(passkeys), totp_added, metadata or {})


def _public_key(attributes: Mapping[str, Any]) -> dict[str, Any] | None:
    try:
        parsed = json.loads(attributes["value"])
    except (KeyError, TypeError, ValueError):
        return None
    options = parsed.get("publicKey") if isinstance(parsed, dict) else None
    return options if isinstance(options, dict) else None


def _parse_flow(body: Any, challenge: str) -> KratosFlow | None:
    """The flow's id, and what its nodes carry: `challenge` names the one with the options."""
    if not isinstance(body, dict):
        return None
    flow_id, ui = body.get("id"), body.get("ui")
    nodes = ui.get("nodes") if isinstance(ui, dict) else None
    if (not isinstance(flow_id, str) or not _valid_token_text(flow_id)
            or not isinstance(nodes, list)):
        return None
    options: dict[str, Any] | None = None
    secret = qr = None
    for node in nodes:
        attributes = node.get("attributes") if isinstance(node, dict) else None
        if not isinstance(attributes, dict):
            return None
        if attributes.get("name") == challenge:
            options = _public_key(attributes)
            if options is None:
                return None
        elif attributes.get("id") == "totp_secret_key":
            text = attributes.get("text")
            secret = text.get("text") if isinstance(text, dict) else None
        elif attributes.get("id") == "totp_qr":
            qr = attributes.get("src")
    return KratosFlow(flow_id, options, secret if isinstance(secret, str) else None,
                      qr if isinstance(qr, str) else None)


def _submitted(result: HttpResult) -> Outcome:
    """Whether Kratos took what a flow was handed; a fault of its own is unavailable."""
    if result.status is HttpStatus.OK:
        return complete()
    if result.status is HttpStatus.DENIED and isinstance(result.body, dict):
        error = result.body.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, int) and code >= 500:  # its database failed, and it says 400
            return unavailable(f"status:{code}")
        return denied("refused")
    if result.status is HttpStatus.CONFLICT:
        error = result.body.get("error") if isinstance(result.body, dict) else None
        reason = error.get("reason") if isinstance(error, dict) else None
        if isinstance(reason, str) and reason.startswith(_DEVICE_REFUSED):
            return denied("refused")
    return unavailable(result.detail)


@dataclass(frozen=True)
class KratosProofClient:
    """The login and settings flows on the public listener, and an identity's proofs on the
    admin one."""

    session: OrySession
    public_url: str
    admin_url: str
    timeout_seconds: float = 5.0
    api_key: str | None = field(default=None, repr=False)

    async def proofs(self, external_id: str) -> tuple[Outcome, KratosProofs | None]:
        """What the identity has set up. The second factor's secret is never asked for."""
        result = await request(
            self.session, "GET",
            _path(self.admin_url, "admin", "identities", "by", "external", external_id),
            params={"include_credential": "passkey"}, api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )
        if result.status is HttpStatus.ABSENT:
            return denied("absent"), None
        if result.status is not HttpStatus.OK:
            return unavailable(result.detail), None
        proofs = _parse_proofs(result.body, external_id)
        return (unavailable("malformed-body"), None) if proofs is None else (complete(), proofs)

    async def set_notes(
        self, found: KratosProofs, notes: Mapping[str, Mapping[str, str]],
    ) -> Outcome:
        """Keep these beside what else the metadata of `found` says."""
        metadata = {**found.metadata_admin, _NOTES: {key: dict(n) for key, n in notes.items()}}
        result = await self._change(found.kratos_identity_id, "/metadata_admin", metadata)
        if result.status is HttpStatus.ABSENT:
            return denied("absent")
        kept = result.body.get("metadata_admin") if isinstance(result.body, dict) else None
        return complete() if kept == metadata else unavailable(result.detail or "notes-mismatch")

    async def set_label(self, kratos_identity_id: str, label: str) -> Outcome:
        """The name Kratos puts beside each passkey and second factor begun from now on."""
        result = await self._change(kratos_identity_id, "/traits/display_name", label)
        return denied("absent") if result.status is HttpStatus.ABSENT else (
            complete() if result.status is HttpStatus.OK else unavailable(result.detail))

    async def _change(self, kratos_identity_id: str, path: str, value: Any) -> HttpResult:
        return await request(
            self.session, "PATCH",
            _path(self.admin_url, "admin", "identities", kratos_identity_id),
            json_body=[{"op": "add", "path": path, "value": value}],
            api_key=self.api_key, timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT},
        )

    async def remove_totp(self, kratos_identity_id: str) -> Outcome:
        """`DELETE /admin/identities/{id}/credentials/totp`; the caller reads back."""
        result = await request(
            self.session, "DELETE",
            _path(self.admin_url, "admin", "identities", kratos_identity_id, "credentials", "totp"),
            api_key=self.api_key, timeout_seconds=self.timeout_seconds,
            expected={204: HttpStatus.OK, 404: HttpStatus.DENIED},
        )
        return _submitted(result)

    async def _begin(
        self, flow: Literal["login", "settings"], challenge: str, *, token: str | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[Outcome, KratosFlow | None]:
        result = await request(
            self.session, "GET", _path(self.public_url, "self-service", flow, "api"),
            params=params, headers=None if token is None else {"X-Session-Token": token},
            timeout_seconds=self.timeout_seconds, expected={200: HttpStatus.OK},
        )
        if result.status is not HttpStatus.OK:
            return unavailable(result.detail), None
        parsed = _parse_flow(result.body, challenge)
        return (unavailable("malformed-body"), None) if parsed is None else (complete(), parsed)

    async def _submit(
        self, flow: Literal["login", "settings"], flow_id: str, body: dict[str, str], *,
        token: str | None = None,
    ) -> HttpResult:
        return await request(
            self.session, "POST", _path(self.public_url, "self-service", flow),
            params={"flow": flow_id}, json_body=body,
            headers=None if token is None else {"X-Session-Token": token},
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 500: HttpStatus.CONFLICT, **_REFUSED},
        )

    async def begin_sign_in(self) -> tuple[Outcome, KratosFlow | None]:
        """A login flow for whoever is there: it names no identity."""
        return await self._begin("login", "passkey_challenge")

    async def sign_in(self, flow_id: str, assertion: str) -> tuple[Outcome, str | None]:
        """The new session's token when a passkey answered the flow's challenge, once."""
        result = await self._submit(
            "login", flow_id, {"method": "passkey", "passkey_login": assertion})
        outcome = _submitted(result)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return outcome, None
        token = result.body.get("session_token") if isinstance(result.body, dict) else None
        if not isinstance(token, str) or not _valid_token_text(token):
            return unavailable("missing-session-token"), None
        return outcome, token

    async def prove_totp(self, token: str, code: str) -> Outcome:
        """Prove the second factor in the session `token` opened."""
        begun, flow = await self._begin("login", "", token=token, params={"aal": "aal2"})
        if flow is None:
            return begun
        return _submitted(await self._submit(
            "login", flow.flow_id, {"method": "totp", "totp_code": code}, token=token))

    async def begin_settings(self, token: str) -> tuple[Outcome, KratosFlow | None]:
        """A settings flow of the session's own identity: any session of it may finish it."""
        return await self._begin("settings", "passkey_create_data", token=token)

    async def add_passkey(self, token: str, flow_id: str, created: str) -> Outcome:
        """Hand Kratos what the device created for the flow's challenge."""
        return _submitted(await self._submit("settings", flow_id, {
            "method": "passkey", "passkey_settings_register": created}, token=token))

    async def add_totp(self, token: str, flow_id: str, code: str) -> Outcome:
        """Set the second factor up with a code its app shows."""
        return _submitted(await self._submit("settings", flow_id, {
            "method": "totp", "totp_code": code}, token=token))

    async def remove_passkey(self, token: str, flow_id: str, credential: str) -> Outcome:
        """Remove one passkey by its id in hex."""
        return _submitted(await self._submit("settings", flow_id, {
            "method": "passkey", "passkey_remove": credential}, token=token))
