"""Authenticate encrypted blobs before trusting their contents. Seal each with a fresh 12-byte
nonce because reusing a nonce under the same AES-GCM key breaks confidentiality and
authentication.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import (
    AEADDecryptionContext,
    AEADEncryptionContext,
    Cipher,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.ciphers.modes import CTR, GCM

__all__ = ["BlobCipher", "InvalidTag"]

# AES-256 requires a 32-byte key. GCM uses a 12-byte nonce.
KEY_BYTES = 32
NONCE_BYTES = 12
#: The authentication tag `seal` leaves at the end.
TAG_BYTES = 16
_BLOCK_BYTES = 16
#: GCM opens the text's first block with this counter; the one before it masks the tag.
_FIRST_COUNTER = 2


class BlobCipher:
    """Validate the key length during construction so a truncated key fails before any blob is
    written.
    """

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError(
                f"blob encryption key must be {KEY_BYTES} bytes, got {len(key)}"
            )
        self._aead = AESGCM(key)
        self._key = AES(key)

    @classmethod
    def from_base64(cls, value: str) -> BlobCipher:
        """Build from the base64-encoded key an operator puts in the env var.

        Generate one with:

            python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
        """
        try:
            key = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("blob encryption key is not valid base64") from exc
        return cls(key)

    def seal(self, plaintext: bytes) -> bytes:
        """`nonce || ciphertext`. A fresh random nonce per call — see module
        docstring on why reuse cannot happen under content addressing."""
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext, None)

    def sealing(self, nonce: bytes) -> AEADEncryptionContext:
        """Seals a text in order, a part at a time; `nonce` is fresh, goes before the first part
        and is never used again, and `finalize`'s `tag` goes after the last."""
        return Cipher(self._key, GCM(nonce)).encryptor()

    def open(self, sealed: bytes) -> bytes:
        """Reject tampered ciphertext, a wrong key or missing nonce because none can establish
        authentic plaintext.
        """
        if len(sealed) < NONCE_BYTES:
            raise ValueError("sealed blob is too short to contain a nonce")
        nonce, ciphertext = sealed[:NONCE_BYTES], sealed[NONCE_BYTES:]
        return self._aead.decrypt(nonce, ciphertext, None)

    def checking(self, nonce: bytes) -> AEADDecryptionContext:
        """Opens a sealed text in order, a part at a time. Nothing it gives is authentic until
        `finalize_with_tag` accepts the tag; it raises `InvalidTag` otherwise."""
        return Cipher(self._key, GCM(nonce)).decryptor()

    def open_part(self, nonce: bytes, offset: int, part: bytes) -> bytes:
        """The text at `offset` for `part` of the ciphertext. It authenticates nothing: use it
        only on what is checked in another way."""
        skipped = offset % _BLOCK_BYTES
        counter = _FIRST_COUNTER + offset // _BLOCK_BYTES
        opening = Cipher(self._key, CTR(nonce + counter.to_bytes(4, "big"))).decryptor()
        opening.update(bytes(skipped))
        return opening.update(part)
