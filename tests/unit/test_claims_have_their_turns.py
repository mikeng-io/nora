"""Whose claims are seen first, subject by subject and part by part: the few that are looked at
first are taken only where all of them would come to the same."""

from __future__ import annotations

import random
from types import SimpleNamespace

from nora.memory.adapters.query_engine_find import Hit
from nora.memory.adapters.query_engine_matches import _by_turns_of


def _claims(dice: random.Random) -> list[Hit]:
    """Claims about a few subjects, the newest first, of which one may have very many."""
    found, whose = [], dice.choice(("a", "aaaaaaab", "abcd"))
    for n in range(dice.choice((0, 5, 40, 120))):
        part = ("fact", "trait", "lesson")[n // 2 % 3]
        subject = dice.choice(whose)
        found.append(Hit(
            SimpleNamespace(part=part, share="lessons" if part == "lesson" else "profiles",
                            group=f"{subject} {part}"),
            SimpleNamespace(graph_id=f"claim {n // 2 if dice.random() < 0.5 else -n}")))
    # Each list names one only once.
    return list({(hit.asked.group, hit.row.graph_id): hit for hit in found}.values())


def test_a_first_look_is_taken_only_where_all_would_come_to_the_same():
    dice, taken, looked_again = random.Random(7), 0, 0
    for _ in range(3_000):
        found, most = _claims(dice), dice.choice((1, 3, 10, 24))
        places = {"profiles": most, "lessons": max(1, most // 4)}
        each, seen = most // 3 + 1, dict[str, int]()
        few = []
        for hit in found:  # As the loop gives them: of each list so many and one more.
            seen[hit.asked.group] = seen.get(hit.asked.group, 0) + 1
            if seen[hit.asked.group] <= each + 1:
                few.append(hit)
        chosen, settled = _by_turns_of(tuple(few), places, each)
        everything, _ = _by_turns_of(tuple(found), places, len(found) + most)
        taken, looked_again = taken + settled, looked_again + (not settled)
        if settled:
            for share, many in places.items():
                assert chosen[share][:many] == everything[share][:many]
                assert (len(chosen[share]) > many) == (len(everything[share]) > many)
    assert taken > 1_000 and looked_again > 100
