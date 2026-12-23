"""How Nora signs in to AWS: as the library does, sending only where her own settings say."""

from __future__ import annotations

import boto3
import botocore.session


def aws_session(region: str) -> boto3.Session:
    """The library's standard sign-in. Neither the environment nor a profile names an address."""
    core = botocore.session.get_session()
    # What she sends goes to AWS only, whatever address the environment or profile names.
    # Set on the session so the role exchange obeys it too.
    core.set_config_variable("ignore_configured_endpoint_urls", True)
    # AWS's client monitoring sends the session token in clear to whatever host it names.
    core.set_config_variable("csm_enabled", False)
    # Files that AWS's first tools left on a machine would be taken before its own role.
    providers = core.get_component("credential_provider")
    for left_over in ("ec2-credentials-file", "boto-config"):
        providers.remove(left_over)
    return boto3.Session(botocore_session=core, region_name=region)
