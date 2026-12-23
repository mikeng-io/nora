"""The key pair an installation signs its notices to devices with (VAPID, RFC 8292)."""

from __future__ import annotations

import base64
import binascii

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def public_half(key: ec.EllipticCurvePrivateKey) -> str:
    """The public key as browsers take it: an uncompressed point, base64url without padding."""
    return _b64(key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def new_key_pair() -> tuple[str, str]:
    """A new pair as (public, private), each base64url without padding."""
    key = ec.generate_private_key(ec.SECP256R1())
    return public_half(key), _b64(key.private_numbers().private_value.to_bytes(32, "big"))


def load_private_key(private: str, *, public: str) -> ec.EllipticCurvePrivateKey:
    """The private half of `public`, or a ValueError that names no value."""
    try:
        raw = base64.b64decode(private + "=" * (-len(private) % 4), altchars=b"-_", validate=True)
        if len(raw) != 32:
            raise ValueError
        key = ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
    except (ValueError, binascii.Error):
        raise ValueError("the private key is not one `nora auth notifications` made") from None
    if public_half(key) != public:
        raise ValueError("the private key does not belong to the public key")
    return key
