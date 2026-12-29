"""The shared assembly renders the exact text that is kept in the reference file.

A changed reference is a change the model sees, so it is never written anew on its own.
"""

from __future__ import annotations

import json
from pathlib import Path

from nora.domain.blocks import (
    ContextBlock,
    assemble,
)
from nora.testing.context_blocks import compose_fixture

GOLDEN: dict[str, str] = json.loads(
    (Path(__file__).parent.parent / "fixtures" / "context_assembly_step1_goldens.json")
    .read_text(encoding="utf-8"),
)


def _blocks() -> list[ContextBlock]:
    """Out of `order` on purpose, with one empty body, and bodies carrying the
    characters a renderer must leave alone (`assemble` renders; it never
    escapes)."""
    return [
        ContextBlock(name="skill_to_check", body=compose_fixture("n body"), order=20),
        ContextBlock(name="lesson_to_check", body=compose_fixture("2026-10-01 Thu"), order=10),
        ContextBlock(name="transcript", body=compose_fixture(""), order=15),
        ContextBlock(name="message_to_consider",
                     body=compose_fixture("a & b <c>\nline2"), order=40),
    ]


def _chosen(blocks: list[ContextBlock]) -> list[ContextBlock]:
    return sorted((b for b in blocks if b.body), key=lambda b: b.order)


# --- (a) assemble ------------------------------------------------------------


def test_assemble_without_a_separator_is_byte_identical_to_master():
    assert assemble(_blocks()) == GOLDEN["assemble-default"]
    assert assemble(_blocks(), sep=None) == GOLDEN["assemble-default"]
    assert assemble([]) == GOLDEN["assemble-empty"] == ""


def test_assemble_with_a_separator_equals_the_hand_join_each_adaptor_writes():
    blocks = _blocks()
    assert assemble(blocks, sep="\n\n") == GOLDEN["assemble-handjoin-nn"]
    assert assemble(blocks, sep="\n") == GOLDEN["assemble-handjoin-n"]
    # The same thing the adaptors write by hand, computed rather than recalled.
    assert assemble(blocks, sep="\n\n") == "\n\n".join(b.render() for b in _chosen(blocks))
    assert assemble(blocks, sep="\n") == "\n".join(b.render() for b in _chosen(blocks))


def test_a_separator_joins_and_does_not_terminate():
    """The default closes every block with a newline; a separator goes BETWEEN
    blocks, so the text ends on the last block's closing tag."""
    blocks = _blocks()
    assert assemble(blocks).endswith("</message_to_consider>\n")
    assert assemble(blocks, sep="\n\n").endswith("</message_to_consider>")
    assert assemble([blocks[2]], sep="\n\n") == ""  # an empty body is dropped


def test_ordering_by_order_holds_with_a_separator():
    blocks = _blocks()
    rendered = assemble(blocks, sep="\n\n")
    names = ("lesson_to_check", "skill_to_check", "message_to_consider")
    positions = [rendered.index(f"<{name} ") for name in names]
    assert positions == sorted(positions)
    assert "<transcript" not in rendered
    assert assemble(list(reversed(blocks)), sep="\n\n") == rendered
