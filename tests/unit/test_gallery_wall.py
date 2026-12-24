"""One page over a unit's posts and what was sent in its rooms: its order, and where it ends."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from nora.domain.api import InvalidCursorError
from nora.media.domain.attachments import FileKey, FilePlace
from nora.media.domain.gallery import GalleryPlace, MediumKey
from nora.media.domain.sent_media import Looked, WallPlace, ms_from, one_page

NOON = datetime(2026, 1, 2, 12, tzinfo=UTC)
NOON_MS = int(NOON.timestamp() * 1000)


def _post(seconds_ago: float) -> WallPlace:
    return WallPlace(GalleryPlace("u", NOON - timedelta(seconds=seconds_ago), MediumKey(
        UUID(int=7), 1)))


def _sent(seconds_ago: float) -> WallPlace:
    return WallPlace(FilePlace("u", NOON_MS - int(seconds_ago * 1000), FileKey("a" * 64, 1)))


def _rows(*places: WallPlace) -> tuple[tuple[WallPlace, WallPlace], ...]:
    return tuple((place, place) for place in places)


def test_nothing_is_given_that_another_source_may_still_have_something_before() -> None:
    # A search found nothing in the newest posts it looked through, and there are more of them.
    posts = Looked[WallPlace]((), through=_post(10))
    rooms = Looked(_rows(_sent(5), _sent(20)))
    assert one_page((posts, rooms), 30) == ((_sent(5),), _post(10))
    assert one_page((Looked[WallPlace](()), rooms), 30) == ((_sent(5), _sent(20)), None)


def test_a_full_page_ends_on_its_last_row_whichever_source_it_is_of() -> None:
    parts = (Looked(_rows(_post(1), _post(3)), through=_post(3)),
             Looked(_rows(_sent(1), _sent(2)), through=_sent(2)))
    assert one_page(parts, 2) == ((_post(1), _sent(1)), _sent(1))
    assert one_page(parts, 3) == ((_post(1), _sent(1), _sent(2)), _sent(2))


def test_a_place_in_one_source_is_a_place_in_the_other() -> None:
    # A post's clock is finer than a message's: what was sent in the same millisecond, before the
    # post, comes after it, and what was sent at that very moment too.
    after = _post(-0.0005).among_files
    assert (after.sent_ms, after.key.position) == (NOON_MS, 0)
    assert _post(0.0005).among_files.sent_ms == NOON_MS - 1
    before = _sent(0).among_posts
    assert before.shared_at == NOON and before.medium.post == UUID(int=2**128 - 1)


@pytest.mark.parametrize("ms", [2**63 - 1, -2**63 + 1])
def test_a_clock_that_names_no_moment_ends_no_walk(ms: int) -> None:
    place = WallPlace(FilePlace("u", ms, FileKey("a" * 64, 1)))
    assert WallPlace.parse(place.last.encode(), "u") == place
    assert place.among_posts.shared_at.utcoffset() == timedelta(0)
    assert (place.order < _post(0).order) is (ms > 0)


def test_a_window_begins_at_the_first_whole_millisecond_in_it() -> None:
    assert ms_from(NOON) == NOON_MS
    assert ms_from(NOON + timedelta(microseconds=1)) == NOON_MS + 1


def test_a_cursor_of_another_unit_or_of_no_shape_is_refused() -> None:
    for place in (_post(1), _sent(1)):
        assert WallPlace.parse(place.last.encode(), "u") == place
        with pytest.raises(InvalidCursorError):
            WallPlace.parse(place.last.encode(), "other")
