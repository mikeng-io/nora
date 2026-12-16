"""Share Markdown parsing, body hashing and last-good reloads between doctrine and Dreamer. Leave
authority, audience and rendering rules with doctrine because objectives have different
contracts. The composition root supplies directories. nora.skills.loader keeps a byte-identical
copy of _FRONTMATTER_RE."""

from .dreamer import DreamerInstructions, InstructionSet
from .frontmatter import InstructionError, ParsedDocument, parse_document
from .reload import DirectoryWatcher, Loaded

__all__ = [
    "DirectoryWatcher",
    "DreamerInstructions",
    "InstructionError",
    "InstructionSet",
    "Loaded",
    "ParsedDocument",
    "parse_document",
]
