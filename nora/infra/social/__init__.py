"""Present social reads through one router so provider details stay outside model input."""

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
from .subjects import PersonsSubjectIndex

__all__ = [
    "EXCEPTION_ROUTES",
    "SUBJECT_INPUTS",
    "TARGET_HANDLE",
    "TARGET_NAMED",
    "TARGET_PERSON",
    "TIER_ZERO_READS",
    "InstagramSocialClient",
    "OpenCliBridgeClient",
    "PersonsSubjectIndex",
    "SocialRouter",
    "TargetKind",
]
