"""Deciding who the faces of one held picture or video are, from a unit's references."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable

from nora.media.domain.face_learning import canonical
from nora.media.domain.faces import Answer, Face, FaceKey, MatcherSettings, Reference, Verdict

_RANK: dict[Verdict, int] = {"sure": 2, "possible": 1, "unknown": 0}


def decide(
    faces: Iterable[Face], references: Iterable[Reference], settings: MatcherSettings
) -> tuple[Answer, ...]:
    """Sure, possible or unknown for the faces of one item: a picture, or a video's sampled frames.

    In one picture a person is given to at most one face; across frames they are one answer. Sure
    needs a lead over the second-nearest person, among the references that reach the face."""
    held = canonical(faces, settings.matcher)
    refs = sorted(set(references), key=lambda r: (r.person, r.face.order))
    if any(r.face.matcher != settings.matcher for r in refs):
        raise ValueError("references from another matcher cannot be compared")
    by_person: dict[str, list[Reference]] = defaultdict(list)
    for ref in refs:
        by_person[ref.person].append(ref)
    by_picture: dict[str, list[Face]] = defaultdict(list)
    for face in held:
        by_picture[face.picture].append(face)
    named: dict[str, list[tuple[Verdict, float, FaceKey, Reference]]] = defaultdict(list)
    unknown: list[FaceKey] = []
    for picture in sorted(by_picture):
        for key, verdict, sim, nearest in _one_picture(by_picture[picture], by_person, settings):
            if nearest is None:
                unknown.append(key)
            else:
                named[nearest.person].append((verdict, sim, key, nearest))
    answers = [_one_person(rows) for rows in named.values()]
    answers += [
        Answer(verdict="unknown", faces=(key,), nearest=None, similarity=None) for key in unknown
    ]
    return tuple(sorted(answers, key=lambda a: a.faces[0]))


def _one_picture(
    faces: list[Face],
    by_person: dict[str, list[Reference]],
    settings: MatcherSettings,
) -> list[tuple[FaceKey, Verdict, float, Reference | None]]:
    """Each face's answer; the nearest face-person pair claims first, so a person names one face."""
    nearest: list[dict[str, tuple[float, Reference]]] = []
    pairs: list[tuple[float, int, str]] = []
    for i, face in enumerate(faces):
        per_person: dict[str, tuple[float, Reference]] = {}
        for person, refs in by_person.items():
            sims = [(math.sumprod(face.vector, r.face.vector), r) for r in refs if r.reaches(face)]
            if not sims:
                continue
            per_person[person] = max(sims, key=lambda pair: pair[0])
            pairs.append((per_person[person][0], i, person))
        nearest.append(per_person)
    given: dict[int, str] = {}
    taken: set[str] = set()
    for sim, i, person in sorted(pairs, key=lambda p: (-p[0], p[1], p[2])):
        if sim < settings.possible_similarity:
            break
        if i not in given and person not in taken:
            given[i] = person
            taken.add(person)
    out: list[tuple[FaceKey, Verdict, float, Reference | None]] = []
    for i, face in enumerate(faces):
        named = given.get(i)
        if named is None:
            out.append((face.key, "unknown", 0.0, None))
            continue
        sim, ref = nearest[i][named]
        second = max((s for p, (s, _) in nearest[i].items() if p != named), default=-1.0)
        sure = sim >= settings.sure_similarity and sim - second >= settings.sure_lead
        out.append((face.key, "sure" if sure else "possible", sim, ref))
    return out


def _one_person(rows: list[tuple[Verdict, float, FaceKey, Reference]]) -> Answer:
    """One answer for all faces naming one person: the strongest verdict, the nearest reference."""
    verdict, sim, _, ref = max(rows, key=lambda r: (_RANK[r[0]], r[1], r[2]))
    return Answer(
        verdict=verdict, faces=tuple(sorted(r[2] for r in rows)), nearest=ref, similarity=sim
    )
