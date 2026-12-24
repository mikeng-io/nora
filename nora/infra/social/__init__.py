"""Present social reads through one router so provider details stay outside model input.
Each read is re-authorized against a frozen allowlist in the process that performs it, never the
process running the model.
"""

from .bridge_client import OpenCliBridgeClient
from .instagram_client import InstagramSocialClient
from .router import (
    EXCEPTION_ROUTES,
    SUBJECT_INPUTS,
    TARGET_HANDLE,
    TARGET_NAMED,
    TARGET_PERSON,
    TIER_ZERO_READS,
    SocialRouter,
    TargetKind,
)
from .subjects import ManagedSubjectIndex, PersonsSubjectIndex

__all__ = [
    "EXCEPTION_ROUTES",
    "SUBJECT_INPUTS",
    "TARGET_HANDLE",
    "TARGET_NAMED",
    "TARGET_PERSON",
    "TIER_ZERO_READS",
    "InstagramSocialClient",
    "ManagedSubjectIndex",
    "OpenCliBridgeClient",
    "PersonsSubjectIndex",
    "SocialRouter",
    "TargetKind",
]
