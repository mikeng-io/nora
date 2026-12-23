"""How Nora signs in to AWS: as the library does, sending only where her own settings say."""

from __future__ import annotations

import boto3
import botocore.session
from botocore.loaders import Loader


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
