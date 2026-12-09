from collections import Counter
from itertools import accumulate, pairwise

from nora.memory.domain.exchanges import exchanges


def test_exchange_boundaries_on_a_measured_fixture():
    # Five short messages, then a quiet gap and a 25-message burst.
    gap_seconds = (1,) * 4 + (601, 600) + (1,) * 23
    timestamps = list(accumulate(gap_seconds, initial=0))
    measured = Counter(later - earlier for earlier, later in pairwise(timestamps))
    assert measured == {1: 27, 600: 1, 601: 1}

    episodes = list(exchanges((at * 1000, index) for index, at in enumerate(timestamps)))
    assert episodes == [list(range(5)), list(range(5, 29)), [29]]
