"""A software authenticator: it answers WebAuthn's options as a browser and its device do."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

_PRESENT, _VERIFIED, _ATTESTED = 0x01, 0x04, 0x40


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _cbor(value: Any) -> bytes:
    """The few CBOR shapes an attestation needs."""
    def head(major: int, size: int) -> bytes:
        if size < 24:
            return bytes([major << 5 | size])
        width, code = (1, 24) if size < 256 else (2, 25)
        return bytes([major << 5 | code]) + size.to_bytes(width, "big")

    if isinstance(value, int):
        return head(0, value) if value >= 0 else head(1, -1 - value)
    if isinstance(value, bytes):
        return head(2, len(value)) + value
    if isinstance(value, str):
        return head(3, len(value.encode())) + value.encode()
    return head(5, len(value)) + b"".join(_cbor(k) + _cbor(v) for k, v in value.items())


@dataclass
class PasskeyDevice:
    """Holds one passkey. `origin` is what its browser says it is on; `verifies` is whether it
    checks its owner, by a face, a finger or a PIN, before it answers."""

    origin: str
    verifies: bool = True
    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1()), repr=False)
    credential: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    user_handle: str = ""

    def _client(self, kind: str, options: dict[str, Any]) -> bytes:
        return json.dumps({"type": kind, "challenge": options["challenge"],
                           "origin": self.origin, "crossOrigin": False}).encode()

    def _flags(self) -> int:
        return _PRESENT | (_VERIFIED if self.verifies else 0)

    def create(self, options: dict[str, Any]) -> dict[str, Any]:
        """What `navigator.credentials.create` returns, as its `toJSON` writes it."""
        self.user_handle = options["user"]["id"]
        point = self.key.public_key().public_numbers()
        public = _cbor({1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, "big"),
                        -3: point.y.to_bytes(32, "big")})
        data = (hashlib.sha256(options["rp"]["id"].encode()).digest()
                + bytes([self._flags() | _ATTESTED]) + bytes(4) + bytes(16)
                + len(self.credential).to_bytes(2, "big") + self.credential + public)
        return self._answer({
            "clientDataJSON": _b64(self._client("webauthn.create", options)),
            "attestationObject": _b64(_cbor({"fmt": "none", "attStmt": {}, "authData": data})),
        })

    def get(self, options: dict[str, Any]) -> dict[str, Any]:
        """What `navigator.credentials.get` returns, as its `toJSON` writes it."""
        client = self._client("webauthn.get", options)
        data = (hashlib.sha256(options["rpId"].encode()).digest()
                + bytes([self._flags()]) + bytes(4))
        signed = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._answer({
            "clientDataJSON": _b64(client), "authenticatorData": _b64(data),
            "signature": _b64(signed), "userHandle": self.user_handle,
        })

    def _answer(self, response: dict[str, Any]) -> dict[str, Any]:
        return {"id": _b64(self.credential), "rawId": _b64(self.credential),
                "type": "public-key", "response": response,
                "authenticatorAttachment": "platform", "clientExtensionResults": {}}
