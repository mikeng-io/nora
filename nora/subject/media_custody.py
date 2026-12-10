"""A sandbox's read of its source's media bytes: one GET by sha256, nothing else.

Declared by the harness and opened with the deployment's media key; absent, media stays
input unreachable. A missing object is absent; any other failure is an outage. Which
item may be read is the caller's revocation-checked `read_media_inputs`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import boto3
from botocore.config import Config as BotoConfig

from nora.infra.blobs import RustfsBlobStore
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.embedder import EmbedderUnavailableError

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

    from nora.config import MediaConfig

__all__ = [
    "PASSWORD_ENV",
    "URL_ENV",
    "USER_ENV",
    "MediaCustodyOutageError",
    "SandboxMediaCustody",
]

URL_ENV = "NORA_EVAL_MEDIA_READ_URL"
USER_ENV = "NORA_EVAL_MEDIA_READ_USER"
PASSWORD_ENV = "NORA_EVAL_MEDIA_READ_PASSWORD"  # noqa: S105 — names an env var


class MediaCustodyOutageError(EmbedderUnavailableError):
    """Custody answered other than with the bytes or their absence."""


class SandboxMediaCustody:
    """Read-only custody: `get` by key, and no put, delete or list."""

    def __init__(self, *, s3_client: S3Client, bucket: str, cipher: BlobCipher, url: str) -> None:
        self.url = url
        self._store = RustfsBlobStore(s3_client=s3_client, bucket=bucket, cipher=cipher)
        self.outages = 0

    @classmethod
    def configured(
        cls, media: MediaConfig, credentials: Mapping[str, str],
        environ: Mapping[str, str] = os.environ,
    ) -> SandboxMediaCustody | None:
        """The harness's environment custody, or `None` when any value is absent."""
        url, user, password = (environ.get(name, "") for name in (
            URL_ENV, USER_ENV, PASSWORD_ENV))
        key = credentials.get(media.encryption_key_env, "") if media.encryption_key_env else ""
        if not (url and user and password and key):
            return None
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.port is None:
            raise ValueError(f"{URL_ENV} must be an http(s) URL with a host and a port")
        client = boto3.client(
            "s3", endpoint_url=url, aws_access_key_id=user, aws_secret_access_key=password,
            # Direct to the declared endpoint: a host proxy never relays media bytes.
            config=BotoConfig(s3={"addressing_style": "path"}, proxies={}),
        )
        return cls(s3_client=client, bucket=media.rustfs.bucket,
                   cipher=BlobCipher.from_base64(key), url=url)

    async def get(self, *, key: str) -> bytes | None:
        """The bytes, `None` for a missing object, or an outage."""
        try:
            return await self._store.get(key=key)
        except Exception as exc:  # noqa: BLE001 — any non-absence is an outage, never bytes
            self.outages += 1
            raise MediaCustodyOutageError(
                f"media custody outage: {type(exc).__name__}",
            ) from None

    async def aclose(self) -> None:
        await self._store.aclose()
