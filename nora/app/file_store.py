"""The S3 client of `[media.rustfs]`, made here for Nora and for her public door alike."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import boto3
from botocore.config import Config as S3Config
from botocore.exceptions import ClientError

from nora.app.startup import StartupError
from nora.infra.aws import aws_session
from nora.infra.blobs.cipher import BlobCipher

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

    from nora.config import Config

#: Seconds, for AWS's own store, which answers in well under one. Each address of the name is
#: tried in turn, and it gives up to 8: at most 48 s when none can be reached, 30 s when one
#: goes silent. A long upload is not cut, because each small part of it has a time of its own.
CONNECT_SECONDS = 3
READ_SECONDS = 15
ATTEMPTS = 2


class _ElsewhereError(Exception):
    """A request was about to go to another host than the region's own."""


def media_cipher(cfg: Config) -> BlobCipher:
    """The cipher of the media key, or `StartupError` in words that hold nothing of the key."""
    name = cfg.media.encryption_key_env
    if not name:
        raise StartupError(
            "media.enabled is true but media.encryption_key_env is not set to the name of a "
            "variable holding a base64 32-byte key")
    raw = cfg.credentials.get(name, "")
    if not raw:
        raise StartupError(f"{name} (media.encryption_key_env) is not set in the environment")
    try:
        return BlobCipher.from_base64(raw)
    except ValueError as exc:
        raise StartupError(
            f"the key in {name} is not a valid base64 32-byte AES-256 key ({exc})") from None


def files_client(cfg: Config, *, connections: int = 10) -> S3Client:
    """A client that keeps at most `connections` open. `StartupError` names the setting that
    leaves none to make, in words that hold no credential."""
    store = cfg.media.rustfs
    if store.region:
        return _by_role(store.region, connections)
    if not store.endpoint:
        raise StartupError("media.rustfs.enabled is true but media.rustfs.endpoint is unset")
    access_key = cfg.credentials.get(store.access_key_env, "")
    secret_key = cfg.credentials.get(store.secret_key_env, "")
    if not access_key or not secret_key:
        raise StartupError(
            "media.rustfs is on but the variables its access_key_env and secret_key_env name "
            "did not both resolve in the environment")
    return boto3.client(
        "s3", endpoint_url=store.endpoint, aws_access_key_id=access_key,
        aws_secret_access_key=secret_key, config=S3Config(max_pool_connections=connections))


def _by_role(region: str, connections: int) -> S3Client:
    """A client of the region's own address, signed in as this process's own role."""
    why = "AWS has no sign-in for this process: give it a role"
    try:
        session = aws_session(region)
        if session.get_credentials() is not None:
            # Set here because the environment and a profile can otherwise choose each of them.
            config = S3Config(
                max_pool_connections=connections, proxies={}, use_fips_endpoint=False,
                connect_timeout=CONNECT_SECONDS, read_timeout=READ_SECONDS,
                retries={"total_max_attempts": ATTEMPTS},
                s3={  # type: ignore[arg-type]  # the stubs lack a profile's dual-stack key
                    "us_east_1_regional_endpoint": "regional", "use_accelerate_endpoint": False,
                    "use_dualstack_endpoint": False})
            client = session.client("s3", config=config, verify=True)
            _keep_home(client, region)
            return client
    except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
        why = f"AWS's library makes no client for it ({type(exc).__name__})"
    raise StartupError(f'[media.rustfs] region "{region}" cannot be used: {why}')


def _keep_home(client: S3Client, region: str) -> None:
    """Send nothing but to the region's own host, with or without the bucket in front."""
    home = urlsplit(client.meta.endpoint_url).netloc

    def _in_its_region(builtins: dict[str, Any], **_: Any) -> None:
        # Last, so the region the library learned from a redirect and remembers is not taken.
        builtins["AWS::Region"] = region

    def _only_home(request: Any, **_: Any) -> None:
        address = urlsplit(request.url)
        if address.scheme != "https" or not f".{address.netloc}".endswith(f".{home}"):
            raise _ElsewhereError(address.netloc)

    client.meta.events.register_last("before-endpoint-resolution.s3", _in_its_region)
    client.meta.events.register("before-sign.s3", _only_home)


def check_bucket(s3: S3Client, *, bucket: str, region: str) -> None:
    """Refuse the start unless the bucket answers from its region. It makes nothing, and quotes
    no answer, because an error's own text can hold the sign-in."""
    try:
        s3.head_bucket(Bucket=bucket)
        return
    except ClientError as exc:
        answer = exc.response.get("ResponseMetadata", {})
        status, held_in = answer.get("HTTPStatusCode"), answer.get("HTTPHeaders", {}).get(
            "x-amz-bucket-region", region)
        why = f"it is in {held_in}" if held_in != region else {
            403: "it refuses this process's role", 404: "it does not exist",
        }.get(status or 0, f"the answer was HTTP {status}")
    except _ElsewhereError as exc:
        why = f"it is reached at another host than the region's own ({exc})"
    except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
        why = f"no answer ({type(exc).__name__})"
    raise StartupError(f'[media.rustfs] bucket "{bucket}" in {region} cannot be used: {why}')
