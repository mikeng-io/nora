"""Format Qwen3-VL embedding chat inputs. The official sequence includes the pooled end token.
Omit it when the server appends one because doubling it changes the embedding.
"""

from __future__ import annotations

import unicodedata
from typing import Literal

__all__ = [
    "DOCUMENT_INSTRUCTION",
    "EOT",
    "FORMAT_VERSION",
    "QUERY_INSTRUCTION",
    "TAIL",
    "Role",
    "head",
    "image_prompt",
    "official_sequence",
    "text_prompt",
]

#: Change the version with prompt or image bounds because vectors from different inputs require
#: re-embedding.
FORMAT_VERSION = 2

#: The default instruction: documents and images.
DOCUMENT_INSTRUCTION = "Represent the user's input."
#: The retrieval query instruction (the vendor's README example and MMEB t2i eval).
QUERY_INSTRUCTION = "Retrieve images or text relevant to the user's query."

EOT = "<|endoftext|>"
TAIL = "<|im_end|>\n<|im_start|>assistant\n"

Role = Literal["query", "document", "image"]


def head(role: Role | str) -> str:
    """The system turn and the opening of the user turn for `role`."""
    instruction = {
        "query": QUERY_INSTRUCTION, "document": DOCUMENT_INSTRUCTION,
        "image": DOCUMENT_INSTRUCTION,
    }[role]
    return "<|im_start|>system\n" + instruction + "<|im_end|>\n<|im_start|>user\n"


def text_prompt(text: str, role: Role | str) -> str:
    """What llama-server is sent for a text: the server appends the end token."""
    return head(role) + unicodedata.normalize("NFC", text) + TAIL


def image_prompt(marker: str) -> str:
    """What llama-server is sent for an image: `marker` is the server's
    multimodal marker (its /props `media_marker`), where the image goes."""
    return head("image") + marker + TAIL


def official_sequence(text: str, role: Role | str) -> str:
    """The whole sequence the model reads for a text, end token included."""
    return head(role) + text + TAIL + EOT
