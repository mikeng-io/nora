"""The wake block descriptions match the fields the model actually reads."""

import re
from datetime import timedelta

import pytest

from nora.app import wake_pass
from nora.domain.block_types import BLOCK_TYPES
from nora.domain.cues import graph_item_cues
from nora.infra.sql.item_registration import item_stimulus
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.adapters.wake_blocks import wake_blocks
from nora.memory.domain.pass_inputs import WakeInput
from nora.memory.domain.retrieval import RetrievalBounds, RetrievalResult
from tests.unit.test_graph_row_render import GROUP, ITEM, NOW

PHRASES = [
    ("notes", "its handle in this list; real note id when id_kind is real"),
    ("what_you_can_read", "graph reads exclude private conversations."),
    ("open_intentions", "recently settled intentions and claims about current situations"),
]


def _text(name: str) -> str:
    block = BLOCK_TYPES[name]
    parts = [block.description, *(gloss for _, gloss in block.annotations)]
    return " ".join(" ".join(parts).split())


def test_the_wake_declares_the_blocks_whose_words_are_pinned_here():
    declared = {block.name for block in wake_pass._BLOCKS}
    assert {"changes", "what_you_can_read"} <= declared


@pytest.mark.parametrize(("name", "phrase"), PHRASES)
def test_the_block_type_keeps_the_sentence_a_reader_needs(name, phrase):
    assert phrase in _text(name)


@pytest.mark.parametrize(("source", "body", "addressed", "label"), [
    ("messages", "Where is the park?", False, "new_record"),
    ("messages", "Where is the park?", True, "new_record_addressed_to_you"),
    ("messages", "I live near the park.", False, "new_record_about_the_sender"),
    ("social_item", "I live near the park.", False, "new_record_about_the_sender"),
    ("messages", "I live near the park.", True,
     "new_record_addressed_to_you new_record_about_the_sender"),
])
def test_agenda_glosses_match_the_rendered_item_attributes(source, body, addressed, label):
    stimulus = item_stimulus(
        source, unit="unit", graph_id=ITEM.graph_id, at=NOW, identity="sender",
        cues=graph_item_cues(body, addressed=addressed),
    )
    assert stimulus is not None
    builder = GraphPresentationBlocks(NOW, GROUP, frozenset())
    bounds = RetrievalBounds(0, 1, 1, NOW - timedelta(days=1), NOW)
    result = RetrievalResult("ok", bounds, (ITEM,))
    (agenda, outcomes), _, _ = wake_blocks(WakeInput((stimulus,)), result, builder, ())
    opening = re.search(r"<item ([^>]+)>", str(agenda.body))
    assert opening is not None
    assert f'kind="{label}"' in opening[1]
    assert ('kind="addressed_to_you"' in str(outcomes.body)) is addressed
    attrs = set(re.findall(r'(\w+)="[^"]*"', opening[1]))
    assert attrs == dict(BLOCK_TYPES["changes"].annotations).keys() == {"kind", "time", "room"}
    assert "when this change became eligible for review" in _text("changes")
    for retired in ("m elements", "marked `own`", "rollup", "Decided", "Owed", "Ruled out"):
        assert retired not in _text("changes")

    transcript_glosses = dict(BLOCK_TYPES["transcript"].annotations)
    assert "graph ID" in transcript_glosses["record_to_cite"]
    assert "recorded send" in transcript_glosses["record_to_cite"]
    assert "source_id" not in transcript_glosses
