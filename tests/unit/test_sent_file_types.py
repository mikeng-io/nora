"""What a sent file's own beginning lets it leave as: never a picture or a film, whose original may
say where it was taken, and never a type a browser would run."""

from __future__ import annotations

import pytest

from nora.media.domain.attachments import SERVED_TYPES, served_type

OPAQUE = "application/octet-stream"


def _box(brand: bytes) -> bytes:
    return b"\x00\x00\x00\x20ftyp" + brand + b"\x00" * 16


@pytest.mark.parametrize(("head", "declared", "sent_as"), [
    (b"%PDF-1.7", "text/html", "application/pdf"),
    (b"PK\x03\x04rest", "", "application/zip"),
    (b"OggS", "image/png", "audio/ogg"),
    (_box(b"M4A "), "", "audio/mp4"),
    (_box(b"mp42"), "audio/mp4", OPAQUE),  # A recorder's brand, which film has too.
    (b"<html>", "application/pdf", OPAQUE),
    (b"<svg ", "image/svg+xml", OPAQUE),
    (b"", "", OPAQUE),
])
def test_a_file_leaves_as_what_its_beginning_proves(
    head: bytes, declared: str, sent_as: str,
) -> None:
    assert served_type(head, declared) == sent_as
    assert sent_as in SERVED_TYPES


@pytest.mark.parametrize("head", [
    b"\xff\xd8\xff\xe1", b"\x89PNG\r\n\x1a\n", b"GIF89a", b"RIFF\x00\x00\x00\x00WEBP",
    b"RIFF\x00\x00\x00\x00AVI ", b"II*\x00", b"MM\x00*", b"\x1aE\xdf\xa3",
    _box(b"heic"), _box(b"avif"), _box(b"isom"), b"\x00\x00\x00\x08moov",
])
@pytest.mark.parametrize("declared", ["", "application/pdf"])
def test_a_picture_or_a_film_under_another_type_does_not_leave(head: bytes, declared: str) -> None:
    assert served_type(head, declared) is None


def test_a_still_picture_called_sound_does_not_leave() -> None:
    assert served_type(_box(b"heic"), "audio/mp4") is None
