"""Learning whose face is whose from the posts Nora holds, everyone together.

Groups from each person's posts are joined, halves of one face too; faces go to the nearest group
and groups are given one to one; a face not given to a member leaves nothing. Still possible:
a partner who never posts, alone more often than the poster over 12+ occasions, is learned as them.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable

from nora.media.domain.face_grouping import average_linkage, best_assignment
from nora.media.domain.faces import (
    Confirmation,
    Face,
    FaceKey,
    Learning,
    MatcherSettings,
    NotLearned,
    Reference,
    Refusal,
)


def learn(
    faces: Iterable[Face],
    settings: MatcherSettings,
    *,
    confirmed: Collection[Confirmation] = (),
    refused: Collection[Refusal] = (),
    withheld: Collection[str] = (),
) -> Learning:
    """Give face groups to people, at most one each, from the faces of one matcher.

    `withheld` people (off, or not yet told) are weighed like everyone else, but nothing is
    named for them and the face that fits them best goes to nobody.
    """
    held = canonical(faces, settings.matcher)
    if not held:
        return Learning(references={}, not_learned={})
    run = _Run(held, settings, confirmed, refused)
    groups = run.groups()
    matched = run.match(groups)
    people = run.people
    scores = [[run.score(person, faces_in) for faces_in in matched] for person in people]
    weights = [[s if eligible else 0.0 for s, eligible in row] for row in scores]
    given = dict(best_assignment(weights))
    blocked = set(withheld)
    references: dict[str, tuple[Reference, ...]] = {}
    not_learned: Counter[NotLearned] = Counter()
    for p, person in enumerate(people):
        reason = _reason(person, run.posts(person), scores[p], given.get(p), blocked, settings)
        if reason is None:
            g = given[p]
            refs = run.references(person, matched[g], groups[g])
            if refs:
                references[person] = refs
                continue
            reason = "no_clear_picture"
        not_learned[reason] += 1
    return Learning(references=references, not_learned=dict(sorted(not_learned.items())))


def canonical(faces: Iterable[Face], matcher: str) -> list[Face]:
    """Faces deduplicated and sorted; a face from another matcher is refused, never compared."""
    held = set(faces)
    other = {f.matcher for f in held} - {matcher}
    if other:
        raise ValueError(f"faces from another matcher cannot be compared: {sorted(other)}")
    return sorted(held, key=lambda f: f.order)


def _reason(
    person: str,
    posts: int,
    scores: list[tuple[float, bool]],
    given: int | None,
    blocked: set[str],
    settings: MatcherSettings,
) -> NotLearned | None:
    """Why a person is not learned, or None when they are."""
    if person in blocked:
        return "withheld"
    if posts < settings.min_face_occasions:
        return "too_few_posts"
    if not any(eligible for _, eligible in scores):
        return "too_few_occasions"
    if given is None:
        return "no_clear_lead"
    top = scores[given][0]
    rest = max(max((s for g, (s, _) in enumerate(scores) if g != given), default=0.0), 0.0)
    if top - rest < settings.min_lead or rest > settings.max_runner_up_share * top:
        return "no_clear_lead"
    return None


class _Run:
    """One learning run over canonical faces: whose evidence each face is, and its occasion."""

    def __init__(
        self,
        held: list[Face],
        settings: MatcherSettings,
        confirmed: Collection[Confirmation],
        refused: Collection[Refusal],
    ) -> None:
        self.held = held
        self.settings = settings
        self.refused = {(r.person, r.picture) for r in refused}
        self.confirmers: dict[FaceKey, set[str]] = defaultdict(set)
        for c in confirmed:
            self.confirmers[(c.picture, c.index)].add(c.person)
        self.occasion = _occasion_classes(held)
        self.people = sorted(
            {f.poster for f in held} | {p for ps in self.confirmers.values() for p in ps}
        )

    def is_evidence_of(self, face: Face, person: str) -> bool:
        """Whether a face counts as one of the person's own posts."""
        if (person, face.picture) in self.refused:
            return False
        return face.poster == person or person in self.confirmers.get(face.key, ())

    def posts(self, person: str) -> int:
        """How many separate occasions of the person's own show any face."""
        return len({self.occasion[f.occasion] for f in self.held if self.is_evidence_of(f, person)})

    def groups(self) -> list[tuple[list[float], int]]:
        """One summed vector and size per face group, found in each person's own evidence."""
        seeds: list[_Group] = []
        for person in self.people:
            pool = [f for f in self.held if self.is_evidence_of(f, person)]
            for members in average_linkage(
                [f.vector for f in pool], [1] * len(pool), self.settings.group_distance
            ):
                if (
                    len({self.occasion[pool[i].occasion] for i in members})
                    >= self.settings.min_occasions
                ):
                    seeds.append(_group(pool[i] for i in members))
        joined = average_linkage(
            [s for s, _, _ in seeds], [n for _, n, _ in seeds], self.settings.group_distance
        )
        groups = [_joined([seeds[i] for i in members]) for members in joined]
        halves = _join_halves(groups, self.settings.same_face_similarity)
        return [(total, size) for total, size, _ in halves]

    def match(self, groups: list[tuple[list[float], int]]) -> list[list[Face]]:
        """Every held face in its nearest group, when its average similarity reaches the cut."""
        centres = [[x / n for x in s] for s, n in groups]
        floor = 1.0 - self.settings.group_distance
        matched: list[list[Face]] = [[] for _ in groups]
        for face in self.held:
            best, best_sim = -1, floor
            for g, centre in enumerate(centres):
                s = math.sumprod(face.vector, centre)
                if s > best_sim or (best < 0 and s == best_sim):
                    best, best_sim = g, s
            if best >= 0:
                matched[best].append(face)
        return matched

    def score(self, person: str, faces_in: list[Face]) -> tuple[float, bool]:
        """The person's score for one group, and whether they have enough occasions for it."""
        own: set[str] = set()
        alone: set[str] = set()
        others: set[str] = set()
        for face in faces_in:
            occasion = self.occasion[face.occasion]
            if self.is_evidence_of(face, person):
                own.add(occasion)
                if face.alone:
                    alone.add(occasion)
            elif face.poster != person:
                others.add(occasion)
        others -= own
        s = self.settings
        score = len(own) + s.alone_weight * len(alone) - s.against_weight * len(others)
        return score, len(own) >= s.min_occasions

    def references(
        self, person: str, faces_in: list[Face], group: tuple[list[float], int]
    ) -> tuple[Reference, ...]:
        """At most `max_references` clear pictures of the person, one per occasion, recent first."""
        s = self.settings
        centre = [x / group[1] for x in group[0]]
        best: dict[str, tuple[float, Face]] = {}
        for face in faces_in:
            if not self.is_evidence_of(face, person):
                continue
            if (
                face.size_px < s.reference_min_size_px
                or face.detector_score < s.reference_min_detector_score
            ):
                continue
            if face.sharpness < s.reference_min_sharpness:
                continue
            occasion = self.occasion[face.occasion]
            closeness = math.sumprod(face.vector, centre)
            if occasion not in best or closeness > best[occasion][0]:
                best[occasion] = (closeness, face)
        newest = sorted((f for _, f in best.values()), key=lambda f: (f.at, f.order), reverse=True)
        return tuple(Reference(person=person, face=f) for f in _spread(newest, s.max_references))


def _spread(newest_first: list[Face], limit: int) -> list[Face]:
    """The newest half of the limit, then the rest spread evenly over the older ones."""
    if len(newest_first) <= limit:
        return newest_first
    recent = (limit + 1) // 2
    older = newest_first[recent:]
    rest = limit - recent
    return newest_first[:recent] + [older[(i * len(older)) // rest] for i in range(rest)]


def _occasion_classes(held: list[Face]) -> dict[str, str]:
    """Each occasion's class: occasions that share a picture, such as a repost, count once."""
    parent: dict[str, str] = {}

    def root(x: str) -> str:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_seen: dict[str, str] = {}
    for face in held:
        a = root(face.occasion)
        b = root(first_seen.setdefault(face.picture, face.occasion))
        if a != b:
            parent[max(a, b)] = min(a, b)
    return {occasion: root(occasion) for occasion in list(parent)}


_Group = tuple[list[float], int, frozenset[str]]


def _group(faces: Iterable[Face]) -> _Group:
    """A group's summed vector, its size and the pictures its faces are in."""
    members = list(faces)
    return _summed(f.vector for f in members), len(members), frozenset(f.picture for f in members)


def _joined(groups: list[_Group]) -> _Group:
    """Several groups as one."""
    return (
        _summed(g[0] for g in groups),
        sum(g[1] for g in groups),
        frozenset().union(*(g[2] for g in groups)),
    )


def _join_halves(groups: list[_Group], min_similarity: float) -> list[_Group]:
    """Join groups with alike centres and no shared picture, most alike first, until none are."""
    groups = list(groups)
    while True:
        best: tuple[float, int, int] | None = None
        for i, (a, _, seen) in enumerate(groups):
            for j in range(i + 1, len(groups)):
                b, _, other = groups[j]
                if seen & other:  # one face is never twice in one picture
                    continue
                cosine = math.sumprod(a, b) / math.sqrt(math.sumprod(a, a) * math.sumprod(b, b))
                if cosine >= min_similarity and (best is None or cosine > best[0]):
                    best = (cosine, i, j)
        if best is None:
            return groups
        _, i, j = best
        groups[i] = _joined([groups[i], groups[j]])
        del groups[j]


def _summed(vectors: Iterable[Iterable[float]]) -> list[float]:
    """The element-wise sum of vectors."""
    total: list[float] = []
    for v in vectors:
        total = [a + b for a, b in zip(total, v, strict=True)] if total else list(v)
    return total
