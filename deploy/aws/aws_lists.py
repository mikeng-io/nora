"""AWS writes tags, and a stack's values and outputs, as lists of pairs. Here they are read, for
deploy.py."""

from collections.abc import Mapping

#: On all that `up` makes, so that what stays when the stack is gone still says whose it is.
STACK_TAG, MODE_TAG = "nora-stack", "nora-mode"


def listed(tags: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


def plain(tags: list[dict[str, str]]) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in tags}


def made_for(tags: Mapping[str, str]) -> str:
    """The stack that a thing belongs to, or nothing when no tag says."""
    return tags.get(STACK_TAG) or tags.get("aws:cloudformation:stack-name", "")


def values_of(stack: dict) -> dict[str, str]:
    return {each["ParameterKey"]: each["ParameterValue"] for each in stack.get("Parameters", [])}


def outputs_of(stack: dict) -> dict[str, str]:
    return {each["OutputKey"]: each["OutputValue"] for each in stack.get("Outputs", [])}


def mode_of(stack: dict) -> str:
    """As it was made. One from before there were two is live."""
    return values_of(stack).get("Mode", "live")
