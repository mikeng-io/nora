"""No prompt renderer can opt out of escaping user content."""

import inspect

from nora.domain.blocks import ContextBlock, render_rows, speaker_label


def test_a_block_is_never_built_with_escaping_off() -> None:
    for renderer in (ContextBlock, ContextBlock.render, render_rows, speaker_label):
        assert "markup" not in inspect.signature(renderer).parameters
