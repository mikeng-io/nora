"""Envelope encryption: each value is sealed with AES-256-GCM under a key made for it alone, and
the master key locks that key. Both are bound to the credential's place."""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nora.domain.credentials import (
    CredentialPlace,
    LockedKey,
    LockingKey,
    MasterKey,
    SealBrokenError,
    SealedCredential,
    SecretValue,
)

_KEY_BYTES = 32
_NONCE_BYTES = 12
_DOES_NOT_OPEN = "a sealed credential does not open in its place"


def seal(value: SecretValue, place: CredentialPlace, key: LockingKey) -> SealedCredential:
    bound_to = place.bound()
    data_key = AESGCM.generate_key(_KEY_BYTES * 8)
    nonce = os.urandom(_NONCE_BYTES)
    return SealedCredential(
        nonce + AESGCM(data_key).encrypt(nonce, value.reveal().encode(), bound_to),
        LockedKey(key.id, key.lock_data_key(data_key, bound_to)))


async def open_sealed(
    sealed: SealedCredential, place: CredentialPlace, key: MasterKey,
) -> SecretValue:
    """Raises `SealBrokenError` for anything but what was sealed for this place."""
    bound_to = place.bound()
    data_key = await key.unlock_data_key(sealed.key.sealed_data_key, bound_to)
    if len(data_key) != _KEY_BYTES:  # whoever holds the public half can lock a shorter one
        raise SealBrokenError(_DOES_NOT_OPEN)
    nonce, closed = sealed.sealed_value[:_NONCE_BYTES], sealed.sealed_value[_NONCE_BYTES:]
    try:
        return SecretValue(AESGCM(data_key).decrypt(nonce, closed, bound_to).decode())
    except (InvalidTag, ValueError):
        raise SealBrokenError(_DOES_NOT_OPEN) from None


async def relock(
    locked: LockedKey, place: CredentialPlace, *, old: MasterKey, new: LockingKey,
) -> LockedKey:
    """The same data key under another master key. The value itself is not needed for it."""
    bound_to = place.bound()
    return LockedKey(new.id, new.lock_data_key(
        await old.unlock_data_key(locked.sealed_data_key, bound_to), bound_to))
