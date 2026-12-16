"""Record shared file handles with the message on every platform. Recognition needs only the text,
so it runs without fetching files even when the opening tool is disabled. ponytail: a link added by
an edit is not recorded here; it still renders as a handle."""

from __future__ import annotations

import dataclasses

from nora.domain.external_files import file_refs_in
from nora.domain.models import NormalizedMessage


async def run(*, message: NormalizedMessage) -> NormalizedMessage:
    """`message` with `external_files` set to the file links in its body, or
    `message` unchanged when there are none."""
    refs = file_refs_in(message.body)
    if not refs:
        return message
    return dataclasses.replace(message, external_files=refs)
