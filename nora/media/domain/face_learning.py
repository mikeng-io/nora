"""Learning whose face is whose from the posts Nora holds, everyone together.

Groups from each person's own posts are joined, every face goes to its nearest group, and groups
are given one to one; a face not given to a member leaves nothing. Still possible: a partner who
never posts and is alone more often than the poster, over 12 or more occasions, is learned as them.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from datetime import timedelta
from itertools import pairwise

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

    `withheld` people (off, or unreadable now) are weighed like everyone else, but nothing is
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
    best = _total(weights)
    given = dict(best_assignment(weights))
    blocked = set(withheld)
    references: dict[str, tuple[Reference, ...]] = {}
    not_learned: Counter[NotLearned] = Counter()
    for p, person in enumerate(people):
        reason = _reason(person, run.posts(person), scores[p], given.get(p), blocked, settings)
        if reason is None and not _clear_lead(weights, p, given[p], best, settings):
            reason = "no_clear_lead"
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
    return None


def _clear_lead(
    weights: list[list[float]], p: int, g: int, best: float, settings: MatcherSettings
) -> bool:
    """Whether the whole assignment loses enough if person `p` may not have group `g`."""
    # Judged jointly because groups are given jointly: a partner's face that is this person's
    # runner-up costs nothing to pass over when it goes to the partner.
    without = [list(row) for row in weights]
    without[p][g] = 0.0
    lead = best - _total(without)
    return lead >= settings.min_lead and lead >= settings.min_lead_share * weights[p][g]


def _total(weights: list[list[float]]) -> float:
    """The greatest total weight of a one-to-one assignment."""
    return sum(weights[r][c] for r, c in best_assignment(weights))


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
        #: Kept under the id of who claimed them, since nobody knows any more who posted them.
        self.unposted = {(c.person, (c.picture, c.index)) for c in confirmed if not c.poster_known}
        self.occasion = _occasion_classes(held, settings.occasion_gap)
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
        seeds: list[tuple[list[float], int]] = []
        for person in self.people:
            pool = [f for f in self.held if self.is_evidence_of(f, person)]
            for members in average_linkage(
                [f.vector for f in pool], [1] * len(pool), self.settings.group_distance
            ):
                if (
                    len({self.occasion[pool[i].occasion] for i in members})
                    >= self.settings.min_occasions
                ):
                    seeds.append((_summed(pool[i].vector for i in members), len(members)))
        joined = average_linkage(
            [s for s, _ in seeds], [n for _, n in seeds], self.settings.group_distance
        )
        return [
            (_summed(seeds[i][0] for i in members), sum(seeds[i][1] for i in members))
            for members in joined
        ]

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
        """The person's score for one group, and whether they may have it: with enough occasions,
        and a face from a post of their own, for what is only claimed teaches nobody's face."""
        posted = any(
            face.poster == person and self.is_evidence_of(face, person)
            and (person, face.key) not in self.unposted for face in faces_in)
        own: set[str] = set()
        alone: set[str] = set()
        others: set[str] = set()
        for face in faces_in:
            occasion = self.occasion[face.occasion]
            if self.is_evidence_of(face, person):
                own.add(occasion)
                if face.alone:
                    alone.add(occasion)
            elif face.poster != person and (face.poster, face.key) not in self.unposted:
                others.add(occasion)
        others -= own
        s = self.settings
        score = len(own) + s.alone_weight * len(alone) - s.against_weight * len(others)
        return score, posted and len(own) >= s.min_occasions

    def references(
        self, person: str, faces_in: list[Face], group: tuple[list[float], int]
    ) -> tuple[Reference, ...]:
        """At most `max_references` clear pictures of the person, one per occasion, recent first,
        and then every one they confirmed: those are kept already, and take the place of none."""
        s = self.settings
        centre = [x / group[1] for x in group[0]]
        best: dict[str, tuple[float, Face]] = {}
        confirmed: list[Face] = []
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
            if person in self.confirmers.get(face.key, ()):
                confirmed.append(face)
                continue
            occasion = self.occasion[face.occasion]
            closeness = math.sumprod(face.vector, centre)
            if occasion not in best or closeness > best[occasion][0]:
                best[occasion] = (closeness, face)
        newest = sorted((f for _, f in best.values()), key=lambda f: (f.at, f.order), reverse=True)
        return tuple(Reference(person=person, face=f) for f in (
            *_spread(newest, s.max_references), *confirmed))


def _spread(newest_first: list[Face], limit: int) -> list[Face]:
    """The newest half of the limit, then the rest spread evenly over the older ones."""
    if len(newest_first) <= limit:
        return newest_first
    recent = (limit + 1) // 2
    older = newest_first[recent:]
    rest = limit - recent
    return newest_first[:recent] + [older[(i * len(older)) // rest] for i in range(rest)]


def _occasion_classes(held: list[Face], gap: timedelta) -> dict[str, str]:
    """Each occasion's class: one shared picture or one poster's posts within `gap` count once."""
    parent: dict[str, str] = {}

    def root(x: str) -> str:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(x: str, y: str) -> None:
        a, b = root(x), root(y)
        if a != b:
            parent[max(a, b)] = min(a, b)

    first_seen: dict[str, str] = {}
    for face in held:
        join(face.occasion, first_seen.setdefault(face.picture, face.occasion))
    in_time = sorted(held, key=lambda f: (f.poster, f.at, f.order))
    for before, after in pairwise(in_time):
        if before.poster == after.poster and after.at - before.at <= gap:
            join(before.occasion, after.occasion)
    return {occasion: root(occasion) for occasion in list(parent)}


def _summed(vectors: Iterable[Iterable[float]]) -> list[float]:
    """The element-wise sum of vectors."""
    total: list[float] = []
    for v in vectors:
        total = [a + b for a, b in zip(total, v, strict=True)] if total else list(v)
    return total
