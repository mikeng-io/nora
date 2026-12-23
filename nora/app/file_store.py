"""The S3 client of `[media.rustfs]`, made here for Nora and for her public door alike."""

from __future__ import annotations

from typing import TYPE_CHECKING

import boto3
from botocore.config import Config as S3Config
from botocore.exceptions import ClientError

from nora.app.startup import StartupError
from nora.infra.aws import aws_session

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

    from nora.config import Config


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
    failed = ""
    try:
        session = aws_session(region)
        if session.get_credentials() is not None:
            # Set here because the environment and a profile can otherwise choose each of them.
            config = S3Config(
                max_pool_connections=connections, proxies={}, use_fips_endpoint=False,
                s3={  # type: ignore[arg-type]  # the stubs lack a profile's dual-stack key
                    "us_east_1_regional_endpoint": "regional", "use_accelerate_endpoint": False,
                    "use_dualstack_endpoint": False})
            return session.client("s3", config=config)
    except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
        failed = f" ({type(exc).__name__})"
    raise StartupError(
        f"cannot sign in to AWS for [media.rustfs] region{failed}: give this process a role")


def check_bucket(s3: S3Client, *, bucket: str, region: str) -> None:
    """Refuse the start unless the bucket answers from its region. It makes nothing, and quotes
    no answer, because an error's own text can hold the sign-in."""
    try:
        found = s3.head_bucket(Bucket=bucket).get("BucketRegion", region)
        if found == region:
            return
        why = f"it is in {found}"
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        why = {403: "it refuses this process's role", 404: "it does not exist"}.get(
            status or 0, f"the answer was HTTP {status}")
    except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
        why = f"no answer ({type(exc).__name__})"
    raise StartupError(f'[media.rustfs] bucket "{bucket}" in {region} cannot be used: {why}')
