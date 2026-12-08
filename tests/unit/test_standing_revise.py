"""Pure mode and schema checks for room Standing revisions."""

from __future__ import annotations

from nora.domain.standing import STANDING_BODY_CEILING_CHARS
from nora.domain.standing_revise import (
    ALLOWED_MODES,
    check_mode,
    check_schema,
    check_stale_base,
)

# --- nora.domain.standing_revise: the pure checks -------------------------


def test_every_allowed_mode_passes():
    for mode in ALLOWED_MODES:
        assert check_mode(mode) is None


def test_computed_told_and_induced_are_not_standing_modes():
    """Standing allows only `deduced`, `abduced`, `said` — the three modes
    other tiers do not share are exactly the ones refused."""
    for mode in ("computed", "told", "induced"):
        refusal = check_mode(mode)
        assert refusal is not None
        assert refusal.reason == "bad_mode"


def test_where_it_stands_is_required():
    refusal = check_schema(where_it_stands="   ", hold_open=None, i_owe=None)
    assert refusal is not None
    assert refusal.reason == "missing_required_section"


def test_a_given_optional_section_must_not_be_blank():
    ok = check_schema(where_it_stands="x", hold_open="whether B is coming", i_owe=None)
    assert ok is None
    refusal = check_schema(where_it_stands="x", hold_open="   ", i_owe=None)
    assert refusal is not None
    assert refusal.reason == "blank_section"


def test_an_omitted_optional_section_is_never_refused():
    assert check_schema(where_it_stands="x", hold_open=None, i_owe=None) is None


def test_an_oversized_hold_open_or_i_owe_is_refused_by_check_schema():
    """R-27: `check_schema` mirrors the body-length ceiling
    (`STANDING_BODY_CEILING_CHARS`) for both optional sections, not only that
    `hold_open`/`i_owe` are non-blank. Left to `Standing.__post_init__` alone,
    an oversized section would reach `standing_revise` (the impure half) and
    raise `ValueError` OUTSIDE this function, where a caller's `except
    Exception` around the whole call reads it as a store failure. The refusal
    is typed and returned here, before a `Standing` is ever built."""
    too_long = "x" * (STANDING_BODY_CEILING_CHARS + 1)
    for kwargs in (
        {"hold_open": too_long, "i_owe": None},
        {"hold_open": None, "i_owe": too_long},
    ):
        refusal = check_schema(where_it_stands="x", **kwargs)
        assert refusal is not None
        assert refusal.reason == "section_too_long"


def test_an_oversized_where_it_stands_is_refused_by_check_schema():
    too_long = "x" * (STANDING_BODY_CEILING_CHARS + 1)
    refusal = check_schema(where_it_stands=too_long, hold_open=None, i_owe=None)
    assert refusal is not None
    assert refusal.reason == "section_too_long"


def test_no_base_asserted_never_refuses():
    assert check_stale_base(base_revision_id=None, current_revision_id=None) is None
    assert check_stale_base(base_revision_id=None, current_revision_id="7") is None


def test_a_base_against_a_room_with_no_revision_yet_is_stale():
    """`current_revision_id is None` is its own branch, ahead of the generic
    mismatch comparison that would also catch it (any id is `!= None`) — kept
    for the friendlier `detail` rather than a bare mismatch message, so the
    assertion pins that detail specifically: removing the branch would not
    change `reason`, only the message a caller logs."""
    refusal = check_stale_base(base_revision_id="0", current_revision_id=None)
    assert refusal is not None
    assert refusal.reason == "stale_base"
    assert "no revision to write against" in refusal.detail


def test_a_base_matching_the_current_revision_passes():
    assert check_stale_base(base_revision_id="3", current_revision_id="3") is None


def test_a_base_behind_the_current_revision_is_stale():
    refusal = check_stale_base(base_revision_id="2", current_revision_id="3")
    assert refusal is not None
    assert refusal.reason == "stale_base"


