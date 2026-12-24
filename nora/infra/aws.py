"""How Nora signs in to AWS and signs a request: as the library does, sending only where her own
settings say."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor

import boto3
import botocore.session
import requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.loaders import Loader

#: One thread may wait for new keys while the other hands out those that are still good.
SIGN_IN_THREADS = 2


class AwsSignInError(Exception):
    """AWS gives this process no sign-in, in words that hold nothing of one."""


def aws_session(region: str) -> boto3.Session:
    """The library's standard sign-in. Neither the environment nor a profile names an address."""
    core = botocore.session.get_session()
    # What she sends goes to AWS only, whatever address the environment or profile names.
    # Set on the session so the role exchange obeys it too.
    core.set_config_variable("ignore_configured_endpoint_urls", True)
    # AWS's client monitoring sends the session token in clear to whatever host it names.
    core.set_config_variable("csm_enabled", False)
    # A folder that the environment, a profile or `~/.aws/models` names could hold other addresses.
    core.register_component("data_loader", Loader(
        extra_search_paths=[Loader.BUILTIN_DATA_PATH], include_default_search_paths=False))
    # Files that AWS's first tools left on a machine would be taken before its own role.
    providers = core.get_component("credential_provider")
    for left_over in ("ec2-credentials-file", "boto-config"):
        providers.remove(left_over)
    return boto3.Session(botocore_session=core, region_name=region)


async def role_signer(
    region: str, service: str,
) -> Callable[[str, str, Mapping[str, str], bytes], Awaitable[Mapping[str, str]]]:
    """Signs requests to `service` as this process's role: the method, the address, the headers and
    the body give the headers to send. `AwsSignInError` when there is no sign-in to begin with."""
    # The library asks the role's own service for keys and waits, now and before they end.
    in_a_thread = functools.partial(
        asyncio.get_running_loop().run_in_executor,
        ThreadPoolExecutor(SIGN_IN_THREADS, thread_name_prefix="aws-sign-in"))
    why, credentials = "AWS has no sign-in for this process: give it a role", None
    try:
        found = await in_a_thread(lambda: aws_session(region).get_credentials())
        if found is not None:  # some ways to sign in ask for the first keys only here
            await in_a_thread(found.get_frozen_credentials)
        credentials = found
    except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
        why = f"AWS's library could not sign in ({type(exc).__name__})"
    if credentials is None:
        raise AwsSignInError(why)

    async def _sign(
        method: str, url: str, headers: Mapping[str, str], body: bytes,
    ) -> Mapping[str, str]:
        keys = await in_a_thread(credentials.get_frozen_credentials)
        signed = AWSRequest(method, url, headers=dict(headers), data=body)
        SigV4Auth(keys, service, region).add_auth(signed)
        return dict(signed.headers.items())

    return _sign


def signed_session(region: str, service: str) -> requests.Session:
    """A session that signs each request to `service` as this process's role, for a library that
    sends from a thread of its own."""
    core = aws_session(region)

    def _sign(request: requests.PreparedRequest) -> requests.PreparedRequest:
        try:
            found = core.get_credentials()
            keys = found.get_frozen_credentials() if found is not None else None
        except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
            raise AwsSignInError(
                f"AWS's library could not sign in ({type(exc).__name__})") from None
        if keys is None:
            raise AwsSignInError("AWS has no sign-in for this process: give it a role")
        # Only what says what is sent: a proxy or the library may change the other headers.
        told = {name: value for name, value in request.headers.items()
                if name.lower().startswith(("content-type", "x-aws-"))}
        signed = AWSRequest(request.method, request.url, headers=told, data=request.body)
        SigV4Auth(keys, service, region).add_auth(signed)
        request.headers.update(signed.headers.items())
        return request

    session = requests.Session()
    # Neither the environment's proxy nor a sign-in it keeps for a host.
    session.trust_env, session.auth = False, _sign
    return session
