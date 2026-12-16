"""The wake block descriptions match the fields the model actually reads."""

import re
from datetime import timedelta

import pytest

from nora.app import wake_pass
from nora.domain.block_types import BLOCK_TYPES
from nora.domain.graph_stimuli import GraphStimulus
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.adapters.wake_blocks import wake_blocks
from nora.memory.domain.pass_inputs import WakeInput
from nora.memory.domain.retrieval import RetrievalBounds, RetrievalResult
from tests.unit.test_graph_row_render import GROUP, ITEM, NOW

PHRASES = [
    ("notes", "its handle in this list; real note id when id_kind is real"),
    ("reads", "graph reads cover the whole unit outside sealed direct rooms."),
]


def _text(name: str) -> str:
    block = BLOCK_TYPES[name]
    parts = [block.description, *(gloss for _, gloss in block.annotations)]
    return " ".join(" ".join(parts).split())


def test_the_wake_declares_the_blocks_whose_words_are_pinned_here():
    declared = {block.name for block in wake_pass._BLOCKS}
    assert {"changes", "reads"} <= declared


@pytest.mark.parametrize(("name", "phrase"), PHRASES)
def test_the_block_type_keeps_the_sentence_a_reader_needs(name, phrase):
    assert phrase in _text(name)


def test_agenda_glosses_match_the_rendered_item_attributes():
    stimulus = GraphStimulus("unit", "new_item", ITEM.graph_id, NOW, "messages")
    builder = GraphPresentationBlocks(NOW, GROUP, frozenset())
    bounds = RetrievalBounds(0, 1, 1, NOW - timedelta(days=1), NOW)
    result = RetrievalResult("ok", bounds, (ITEM,))
    (agenda, _), _, _ = wake_blocks(WakeInput((stimulus,)), result, builder, ())
    opening = re.search(r"<item ([^>]+)>", str(agenda.body))
    assert opening is not None
    attrs = set(re.findall(r'(\w+)="[^"]*"', opening[1]))
    assert attrs == dict(BLOCK_TYPES["changes"].annotations).keys() == {"kind", "time", "room"}
    assert "when the change became due for a look" in _text("changes")
    for retired in ("m elements", "marked `own`", "rollup", "Decided", "Owed", "Ruled out"):
        assert retired not in _text("changes")

    transcript_glosses = dict(BLOCK_TYPES["transcript"].annotations)
    assert "graph ID to cite" in transcript_glosses["item"]
    assert "woken for" in transcript_glosses["item"]
    assert "another person's message" in transcript_glosses["item"]
    assert "source_id" not in transcript_glosses
