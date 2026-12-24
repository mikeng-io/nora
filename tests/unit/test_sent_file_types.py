"""What a sent file's own bytes let it leave as: never a picture or a film, whose original may say
where it was taken, and never a type a browser would run. What its sender calls it is not asked."""

from __future__ import annotations

import pytest

from nora.media.domain.attachments import SERVED_TYPES, holds_tracks, served_type, tracks_in

OPAQUE = "application/octet-stream"


def _box(brand: bytes) -> bytes:
    return b"\x00\x00\x00\x20ftyp" + brand + b"\x00" * 16


def _track(kind: bytes) -> bytes:
    return b"\x00\x00\x00\x21hdlr" + b"\x00" * 8 + kind + b"\x00" * 13


@pytest.mark.parametrize(("head", "sent_as"), [
    (b"%PDF-1.7", "application/pdf"),
    (b"PK\x03\x04rest", "application/zip"),
    (b"OggS", "audio/ogg"),
    (b"<html>", OPAQUE),
    (b"<svg ", OPAQUE),
    (b"", OPAQUE),
])
def test_a_file_leaves_as_what_its_beginning_proves(head: bytes, sent_as: str) -> None:
    assert served_type(head) == sent_as
    assert sent_as in SERVED_TYPES


@pytest.mark.parametrize("head", [
    b"\xff\xd8\xff\xe1", b"\x89PNG\r\n\x1a\n", b"GIF89a", b"RIFF\x00\x00\x00\x00WEBP",
    b"RIFF\x00\x00\x00\x00AVI ", b"II*\x00", b"MM\x00*", b"\x1aE\xdf\xa3",
    _box(b"heic"), _box(b"avif"), b"\x00\x00\x00\x08moov", b"8BPS\x00\x01", b"\xff\x0a\x00",
    b"\x00\x00\x00\x0cJXL \r\n\x87\n", b"OggS\x00\x02\x80theora",
])
def test_a_picture_or_a_film_does_not_leave(head: bytes) -> None:
    assert not holds_tracks(head) and served_type(head) is None


@pytest.mark.parametrize("brand", [b"M4A ", b"isom", b"mp42"])
@pytest.mark.parametrize(("tracks", "sent_as"), [
    ([b"soun"], "audio/mp4"), ([b"soun", b"vide"], None), ([b"vide"], None),
    ([b"soun", b"pict"], None), ([], None),
])
def test_only_its_tracks_tell_sound_from_film(
    brand: bytes, tracks: list[bytes], sent_as: str | None,
) -> None:
    head = _box(brand)
    assert holds_tracks(head)
    assert served_type(head, tracks_in(b"".join(map(_track, tracks)))) == sent_as
