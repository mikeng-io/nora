"""Recognition learns whose face is whose from held posts, as the recognition design rules."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta

import pytest

from nora.media.domain.face_learning import learn
from nora.media.domain.faces import Confirmation, Learning, MatcherSettings, Refusal
from tests.unit.face_fixtures import SETTINGS, Album


def _identities(album: Album, learning: Learning) -> dict[str, set[str]]:
    """Which generated identity each learned person's references really show."""
    return {
        person: {album.truth[r.face.key] for r in refs}
        for person, refs in learning.references.items()
    }


def _shown(album: Album, learning: Learning) -> set[str]:
    return {identity for ids in _identities(album, learning).values() for identity in ids}


def _strangers(album: Album, poster: str, count: int) -> None:
    """Posts each showing a different stranger, so no face but the poster's recurs."""
    for n in range(count):
        album.post(poster, f"{poster}-passer-by-{n}")


def test_a_partner_who_posts_and_is_most_seen_is_not_learned_as_the_poster() -> None:
    album = Album()
    album.posts("a", 4, "a")
    album.posts("a", 5, "a", "b")
    album.posts("a", 5, "b")
    album.posts("b", 14, "b")
    album.posts("b", 2, "a", "b")

    learning = learn(album.faces, SETTINGS)

    assert _identities(album, learning) == {"a": {"a"}, "b": {"b"}}


def test_a_friend_in_other_peoples_posts_counts_against_being_the_posters_face() -> None:
    album = Album()
    album.posts("a", 8, "a")
    album.posts("a", 6, "friend")
    assert learn(album.faces, SETTINGS).not_learned == {"no_clear_lead": 1}

    for other in ("c", "d", "e", "f"):
        album.posts(other, 2, "friend")
    assert _identities(album, learn(album.faces, SETTINGS)) == {"a": {"a"}}


def test_a_partner_who_never_posts_but_is_in_most_posts_is_not_learned() -> None:
    album = Album()
    album.posts("a", 7, "a", "b")
    album.posts("a", 5, "a")
    album.post("a", "b")

    learning = learn(album.faces, SETTINGS)

    assert _identities(album, learning) == {"a": {"a"}}


def test_a_partner_who_never_posts_and_is_alone_more_often_is_still_learned_as_the_poster() -> None:
    """A limit of the rules, kept visible: nothing counts against a face that never posts."""
    album = Album()
    album.posts("a", 8, "a", "b")
    album.posts("a", 2, "a")
    album.posts("a", 5, "b")

    assert _identities(album, learn(album.faces, SETTINGS)) == {"a": {"b"}}


def test_a_partner_seen_as_often_as_the_poster_leaves_both_unlearned() -> None:
    album = Album()
    album.posts("a", 8, "a", "b")
    album.posts("a", 3, "a")
    album.posts("a", 3, "b")

    learning = learn(album.faces, SETTINGS)

    assert learning.references == {}
    assert learning.not_learned == {"no_clear_lead": 1}


def test_a_lead_under_three_tenths_of_the_score_leaves_them_unlearned() -> None:
    album = Album()
    album.posts("a", 10, "a", "b")
    album.posts("a", 5, "a")
    album.posts("a", 3, "b")
    assert learn(album.faces, SETTINGS).not_learned == {"no_clear_lead": 1}

    clear = Album()
    clear.posts("a", 10, "a", "b")
    clear.posts("a", 5, "a")
    clear.posts("a", 1, "b")
    assert _identities(clear, learn(clear.faces, SETTINGS)) == {"a": {"a"}}


def test_a_lead_under_two_leaves_them_unlearned_whatever_its_share() -> None:
    any_share = MatcherSettings(matcher=SETTINGS.matcher, min_lead_share=0.0)
    album = Album()
    album.posts("a", 8, "a", "b")
    album.posts("a", 3, "a")
    album.post("a", "a", "stranger")
    album.posts("a", 2, "b")
    assert _identities(album, learn(album.faces, any_share)) == {"a": {"a"}}

    album.post("a", "b")
    assert learn(album.faces, any_share).not_learned == {"no_clear_lead": 1}


def test_a_couple_posting_each_other_is_learned_though_each_is_the_others_runner_up() -> None:
    album = Album()
    for me, other in (("a", "b"), ("b", "a")):
        album.posts(me, 7, me)
        album.posts(me, 6, other)
        album.post(me, me, other)

    learning = learn(album.faces, SETTINGS)

    assert _identities(album, learning) == {"a": {"a"}, "b": {"b"}}


def test_the_joint_lead_refuses_a_couple_when_swapping_them_costs_little() -> None:
    album = Album()
    album.posts("a", 7, "a")
    album.posts("a", 7, "b")
    album.post("a", "a", "b")
    album.posts("b", 8, "b")
    album.posts("b", 7, "a")
    album.post("b", "a", "b")

    learning = learn(album.faces, SETTINGS)

    assert learning.references == {}
    assert learning.not_learned == {"no_clear_lead": 2}


def test_two_people_often_in_each_others_posts_are_each_learned_as_themselves() -> None:
    album = Album()
    for me, other in (("a", "b"), ("b", "a")):
        album.posts(me, 7, me)
        album.posts(me, 5, other)
        album.post(me, me, other)

    learning = learn(album.faces, SETTINGS)

    assert _identities(album, learning) == {"a": {"a"}, "b": {"b"}}


def test_fewer_than_twelve_occasions_with_a_face_learns_nothing_and_says_so() -> None:
    album = Album()
    album.posts("a", 11, "a")

    assert learn(album.faces, SETTINGS) == Learning(references={}, not_learned={"too_few_posts": 1})

    album.posts("a", 1, "a")
    assert _identities(album, learn(album.faces, SETTINGS)) == {"a": {"a"}}


def test_a_face_in_two_of_someones_occasions_is_never_theirs() -> None:
    album = Album()
    album.posts("a", 9, "a")
    album.posts("a", 3, "a", "stranger")
    album.posts("b", 2, "stranger")
    _strangers(album, "b", 10)

    learning = learn(album.faces, SETTINGS)

    assert _identities(album, learning) == {"a": {"a"}}
    assert learning.not_learned == {"too_few_occasions": 1}


def test_a_face_seen_alone_counts_for_more_than_one_in_a_crowd() -> None:
    album = Album()
    album.posts("a", 6, "a", "b")
    album.posts("a", 4, "b", "stranger")
    album.posts("a", 5, "a")

    assert _identities(album, learn(album.faces, SETTINGS)) == {"a": {"a"}}


def test_an_evening_of_stories_is_one_occasion_and_teaches_nobody_the_friend_in_them() -> None:
    album = Album()
    for n in range(12):
        album.post("a", "friend", occasion=f"frame-{n}", day=0)
        face = album.faces[-1]
        album.faces[-1] = replace(face, at=face.at + timedelta(minutes=20 * n))
    learning = learn(album.faces, SETTINGS)
    assert learning.references == {} and learning.not_learned == {"too_few_posts": 1}


def test_ten_pictures_of_one_occasion_count_as_one_occasion() -> None:
    album = Album()
    for _ in range(10):
        album.post("a", "a", occasion="one-dinner")
    album.posts("a", 10, "a")

    assert learn(album.faces, SETTINGS).not_learned == {"too_few_posts": 1}

    separate = Album()
    separate.posts("a", 20, "a")
    assert _identities(separate, learn(separate.faces, SETTINGS)) == {"a": {"a"}}


def test_the_same_picture_reposted_counts_once() -> None:
    album = Album()
    (original,) = album.post("a", "a", picture="same-bytes")
    for _ in range(3):
        album.post("a", "a", picture="same-bytes", vectors=(original.vector,))
    album.posts("a", 10, "a")

    assert learn(album.faces, SETTINGS).not_learned == {"too_few_posts": 1}


def _withheld_album() -> Album:
    """Someone whose face fits them best, and fits the friend who posts it most, after them."""
    album = Album()
    album.posts("a", 12, "a")
    album.posts("b", 14, "a")
    album.posts("b", 6, "b")
    album.posts("b", 2, "a", "b")
    return album


def test_someone_off_is_weighed_but_named_for_nobody() -> None:
    album = _withheld_album()
    assert "a" in _shown(album, learn(album.faces, SETTINGS))

    learning = learn(album.faces, SETTINGS, withheld={"a"})

    assert "a" not in learning.references
    assert "a" not in _shown(album, learning)
    assert learning.not_learned["withheld"] == 1


def test_a_stranger_often_in_one_persons_posts_is_never_in_the_output() -> None:
    album = Album()
    album.posts("a", 6, "a")
    album.posts("a", 4, "a", "stranger")
    album.posts("a", 2, "stranger")

    learning = learn(album.faces, SETTINGS)

    assert _identities(album, learning) == {"a": {"a"}}
    stranger = {f.vector for f in album.faces if album.truth[f.key] == "stranger"}
    assert not stranger & {r.face.vector for refs in learning.references.values() for r in refs}


def test_thats_me_counts_as_one_more_post_of_theirs() -> None:
    album = Album()
    album.posts("a", 2, "a")
    _strangers(album, "a", 9)
    album.posts("b", 12, "b")
    _, mine = album.post("b", "b", "a")
    assert "a" not in learn(album.faces, SETTINGS).references

    learning = learn(album.faces, SETTINGS, confirmed={Confirmation("a", mine.picture, mine.index)})

    assert _identities(album, learning) == {"a": {"a"}, "b": {"b"}}


@pytest.mark.parametrize("claims", [12, 60])
@pytest.mark.parametrize("off", [False, True])
def test_no_number_of_claims_gives_a_face_to_somebody_who_never_posted_it(
    claims: int, off: bool,
) -> None:
    album = Album()
    album.posts("a", 14, "a")
    album.posts("owner", 14, "owner")
    said = [album.post(f"poster-{n}-{who}", who)[0]
            for n in range(claims) for who in ("owner", "stranger")]

    learning = learn(album.faces, SETTINGS, withheld={"owner"} if off else (), confirmed={
        Confirmation("c", face.picture, face.index) for face in said})

    expected = {"a": {"a"}} if off else {"a": {"a"}, "owner": {"owner"}}
    assert _identities(album, learning) == expected


def test_claims_whose_pictures_are_gone_weigh_for_nobody_and_against_nobody() -> None:
    album = Album()
    for n in range(12):
        album.post("owner", "owner", f"passer-by-{n}")
    said = [album.post("c", "owner")[0] for _ in range(60)]  # Kept as one of the claimer's.

    learning = learn(album.faces, SETTINGS, confirmed={
        Confirmation("c", face.picture, face.index, poster_known=False) for face in said})

    assert _identities(album, learning) == {"owner": {"owner"}}


def test_references_fed_back_keep_a_person_learned_after_their_posts_expire() -> None:
    album = Album()
    album.posts("a", 14, "a")
    first = learn(album.faces, SETTINGS)
    kept = [r.face for r in first.references["a"]]

    again = learn(kept, SETTINGS)

    assert set(again.references["a"]) == set(first.references["a"])


def test_a_removed_reference_is_not_used_again_after_its_posts_expired() -> None:
    album = Album()
    album.posts("a", 14, "a")
    first = learn(album.faces, SETTINGS)
    kept = [r.face for r in first.references["a"]]
    removed = kept[0].picture

    second = learn(kept, SETTINGS, refused={Refusal("a", removed)})

    assert _identities(album, second) == {"a": {"a"}}
    assert removed not in {r.face.picture for r in second.references["a"]}


def test_a_refused_picture_does_not_count_toward_the_minimum() -> None:
    album = Album()
    album.posts("a", 12, "a")
    refused = album.faces[0].picture

    assert learn(album.faces, SETTINGS, refused={Refusal("a", refused)}).not_learned == {
        "too_few_posts": 1
    }


def test_references_fed_back_with_their_posts_change_nothing() -> None:
    album = Album()
    album.posts("a", 10, "a")
    album.posts("a", 2, "a", "stranger")
    first = learn(album.faces, SETTINGS)

    again = learn([*album.faces, *(r.face for r in first.references["a"])], SETTINGS)

    assert again == first


def test_references_are_bounded_clear_recent_and_one_per_occasion() -> None:
    album = Album()
    for _ in range(30):
        album.post("a", "a")
        album.post("a", "a", occasion=album.faces[-1].occasion, size=20)
    settings = MatcherSettings(matcher=SETTINGS.matcher, max_references=6)

    refs = learn(album.faces, settings).references["a"]

    assert len(refs) == 6
    assert len({r.face.occasion for r in refs}) == 6
    assert all(r.face.size_px >= settings.reference_min_size_px for r in refs)
    days = sorted((r.face.at for r in refs), reverse=True)
    newest = sorted({f.at for f in album.faces if f.size_px >= 40}, reverse=True)
    assert days[:3] == newest[:3]
    assert days[-1] < newest[len(newest) // 2]


def _mixed_album() -> Album:
    album = Album(seed=11)
    album.posts("a", 4, "a")
    album.posts("a", 5, "a", "b")
    album.posts("a", 5, "b")
    album.posts("b", 14, "b")
    album.posts("b", 2, "a", "b")
    album.posts("c", 6, "c", "stranger")
    album.posts("c", 6, "c")
    album.posts("d", 12, "d")
    return album


def test_input_order_never_changes_the_result_and_reruns_agree() -> None:
    album = _mixed_album()
    expected = learn(album.faces, SETTINGS, withheld={"d"})
    assert _identities(album, expected) == {"a": {"a"}, "b": {"b"}, "c": {"c"}}

    for seed in range(5):
        shuffled = list(album.faces)
        random.Random(seed).shuffle(shuffled)
        assert learn(shuffled, SETTINGS, withheld={"d"}) == expected


def test_faces_from_another_matcher_are_refused_not_compared() -> None:
    album = Album()
    album.posts("a", 3, "a")
    other = Album(matcher="another-matcher")
    other.posts("a", 3, "a")

    with pytest.raises(ValueError, match="another matcher"):
        learn([*album.faces, *other.faces], SETTINGS)


def test_no_faces_and_one_face_learn_nothing() -> None:
    assert learn([], SETTINGS) == Learning(references={}, not_learned={})

    album = Album()
    album.post("a", "a")
    assert learn(album.faces, SETTINGS) == Learning(references={}, not_learned={"too_few_posts": 1})
