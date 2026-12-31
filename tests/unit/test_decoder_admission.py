"""Which processes a trial's guard lets start: a pinned decoder, in one shape, and nothing else."""

from __future__ import annotations

import subprocess

import pytest

from nora.infra.vision.preprocess import image_args
from nora.subject.decoder_admission import PinnedDecoders, admits, decoders_admitted

PINNED = PinnedDecoders("/generated/ffmpeg", "/generated/ffprobe")
PIPED = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}


@pytest.mark.parametrize(("argv", "admitted"), [
    ([PINNED.ffmpeg, *image_args()[1:]], True),
    (image_args(), False),  # whatever `ffmpeg` the path finds
    ([PINNED.ffprobe, *image_args()[1:]], False),
    ([PINNED.ffmpeg, *image_args()[1:-1], "/generated/written.jpg"], False),
    ([PINNED.ffmpeg, *image_args()[1:], "-y"], False),
])
def test_a_still_picture_is_readied_by_the_pinned_decoder_alone(argv, admitted):
    assert not admits((None, argv), PIPED)
    with decoders_admitted(PINNED):
        assert admits((None, argv), PIPED) is admitted
    assert not admits((None, argv), PIPED)
