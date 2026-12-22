"""Average-linkage grouping and one-to-one assignment, in the standard library only.

Similarity is the dot product of unit vectors, so the average similarity between two groups is
the dot product of their summed vectors over the product of their sizes. Both functions are
deterministic for a given input order; callers sort their input first.
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Sequence

_INF = float("inf")


def average_linkage(
    sums: Sequence[Sequence[float]], sizes: Sequence[int], max_distance: float
) -> list[list[int]]:
    """Group items by average linkage on cosine distance, cut at `max_distance`.

    Each item is a group already: its summed unit vectors and how many it holds. Returns the
    flat groups as lists of item indexes.
    """
    n = len(sums)
    floor = 1.0 - max_distance
    sim = [array("d", bytes(8 * n)) for _ in range(n)]
    for i in range(n):
        si, row = sums[i], sim[i]
        for j in range(i + 1, n):
            s = math.sumprod(si, sums[j]) / (sizes[i] * sizes[j])
            row[j] = s
            sim[j][i] = s
    size = list(sizes)
    members = [[i] for i in range(n)]
    active = set(range(n))
    groups: list[list[int]] = []
    chain: list[int] = []
    # Nearest-neighbour chain: a reciprocal nearest pair at or above the floor merges; a group
    # whose nearest is below the floor never merges again, because an average cannot exceed
    # the larger of the two it averages.
    while active:
        if not chain:
            chain.append(min(active))
        top = chain[-1]
        prev = chain[-2] if len(chain) > 1 else -1
        best, best_sim = -1, -_INF
        row = sim[top]
        for k in active:
            if k == top:
                continue
            s = row[k]
            if s > best_sim or (s == best_sim and best != prev and (k == prev or k < best)):
                best, best_sim = k, s
        if best < 0 or best_sim < floor:
            groups.append(sorted(members[top]))
            active.discard(top)
            chain.pop()
            continue
        if best != prev:
            chain.append(best)
            continue
        chain.pop()
        chain.pop()
        keep, gone = min(top, best), max(top, best)
        nk, ng = size[keep], size[gone]
        rk, rg = sim[keep], sim[gone]
        active.discard(gone)
        for k in active:
            if k != keep:
                s = (nk * rk[k] + ng * rg[k]) / (nk + ng)
                rk[k] = s
                sim[k][keep] = s
        size[keep] = nk + ng
        members[keep].extend(members[gone])
    return sorted(groups)


def best_assignment(weights: Sequence[Sequence[float]]) -> list[tuple[int, int]]:
    """The (row, column) pairs, each row and column at most once, with the greatest total weight.

    Only positive weights count; a pair whose weight is not positive is never returned.
    """
    rows = len(weights)
    cols = len(weights[0]) if rows else 0
    if not rows or not cols:
        return []
    flip = rows > cols
    if flip:
        cost = [[-max(weights[r][c], 0.0) for r in range(rows)] for c in range(cols)]
    else:
        cost = [[-max(w, 0.0) for w in row] for row in weights]
    pairs = _hungarian(cost)
    if flip:
        pairs = [(r, c) for c, r in pairs]
    return sorted((r, c) for r, c in pairs if weights[r][c] > 0.0)


def _hungarian(cost: list[list[float]]) -> list[tuple[int, int]]:
    """Kuhn-Munkres with potentials for at most as many rows as columns; minimises total cost."""
    n, m = len(cost), len(cost[0])
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    owner, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        owner[0] = i
        j0 = 0
        minv = [_INF] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = owner[j0], _INF, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if owner[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            owner[j0] = owner[j1]
            j0 = j1
    return [(owner[j] - 1, j - 1) for j in range(1, m + 1) if owner[j]]
