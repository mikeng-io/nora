"""The master key as a file that only the main process may read, and its public half as another
that the door reads.

It is an X25519 key in PEM. It locks by HPKE (RFC 9180), the standard way to seal something to a
public key, as `cryptography` implements it."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.hpke import AEAD, KDF, KEM, Suite
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from nora.domain.credentials import MasterKeyError, SealBrokenError

_SUITE = Suite(KEM.X25519, KDF.HKDF_SHA256, AEAD.AES_256_GCM)
#: Any right of the file's group or of others.
_BEYOND_THE_OWNER = 0o077


class FileLockingKey:
    """The public half. Whoever has it can seal for this instance and open nothing."""

    def __init__(self, key: X25519PublicKey) -> None:
        self._key = key
        digest = hashes.Hash(hashes.SHA256())
        digest.update(key.public_bytes_raw())
        self.id = f"x25519:{digest.finalize().hex()[:32]}"

    @classmethod
    def read(cls, path: Path) -> FileLockingKey:
        try:
            key = load_pem_public_key(path.read_bytes())
        except (OSError, ValueError, UnsupportedAlgorithm):
            raise MasterKeyError(
                f"the public half of the master key cannot be read from {path}") from None
        if not isinstance(key, X25519PublicKey):
            raise MasterKeyError(f"{path} holds another kind of key than X25519")
        return cls(key)

    def lock_data_key(self, data_key: bytes, bound_to: bytes) -> bytes:
        return _SUITE.encrypt(data_key, self._key, info=bound_to)


class FileMasterKey:
    def __init__(self, key: X25519PrivateKey) -> None:
        self._key = key
        self.public_half = FileLockingKey(key.public_key())

    @classmethod
    def read(cls, path: Path) -> FileMasterKey:
        """Refuses a file that its group or others may read, write or run."""
        try:
            with path.open("rb") as file:
                about = os.fstat(file.fileno())
                if not stat.S_ISREG(about.st_mode) or about.st_mode & _BEYOND_THE_OWNER:
                    raise MasterKeyError(
                        f"the master key at {path} must be a file of mode 0600 or 0400")
                key = load_pem_private_key(file.read(), password=None)
        except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
            raise MasterKeyError(f"the master key cannot be read from {path}") from None
        if not isinstance(key, X25519PrivateKey):
            raise MasterKeyError(f"{path} holds another kind of key than X25519")
        return cls(key)

    async def unlock_data_key(self, sealed_data_key: bytes, bound_to: bytes) -> bytes:
        try:
            return _SUITE.decrypt(sealed_data_key, self._key, info=bound_to)
        except (InvalidTag, ValueError):
            raise SealBrokenError("a credential's key does not open in its place") from None


def make_master_key(path: Path, public_path: Path) -> None:
    """Write a new master key and its public half. A file that is there is never replaced,
    because every credential locked under it would be lost."""
    if path.exists() or public_path.exists():
        raise FileExistsError("there is a master key or a public half already")
    key = X25519PrivateKey.generate()
    for target, mode, content in (
        (path, 0o600, key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())),
        (public_path, 0o644, key.public_key().public_bytes(
            Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)),
    ):
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as file:
            os.fchmod(file.fileno(), mode)  # a strict umask would keep the door from its half
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
