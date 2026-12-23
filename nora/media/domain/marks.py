"""The marks on one picture: each face found in it, and whose it may be said to be. Whatever may be
told to nobody else leaves no sign in what everybody is told."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor
from nora.domain.faces import FaceResult
from nora.media.domain.face_decision import decide
from nora.media.domain.faces import Face, MatcherSettings, Reference
from nora.media.domain.gallery import MediumKey, medium_in

MarkState = Literal["recognised", "confirmed", "maybe_you", "unnamed"]
#: How much of two boxes must be the same for them to be one face, found on two looks.
_SAME_PLACE = 0.5

RawBox = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class Box:
    """A place in a picture, in fractions of its width and height as it is shown upright."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class Mark:
    """One face, or a named person whose face was not found; `person` is their canonical id."""

    id: str
    state: MarkState
    person: str | None
    box: Box | None


def _id(key: MediumKey, **which: object) -> str:
    return encode_cursor({"v": 1, "m": str(key.post), "p": key.position, **which})


def decode_face(token: str) -> tuple[MediumKey, RawBox] | None:
    """The medium and the place of a face that a mark's id names; None for a mark without one."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    key, box = medium_in(data, {"v", "m", "p", "f", "b"}), data.get("b")
    if key is None or not isinstance(box, list) or len(box) != 4 or any(
            type(n) is not int for n in (*box, data["f"])) or min(box[2:]) <= 0:
        return None
    x, y, width, height = box
    return key, (x, y, width, height)


def face_at(found: FaceResult, box: RawBox) -> int | None:
    """Which face is still at `box`, or None when there is none."""
    def shared(other: RawBox) -> float:
        (x, y, w, h), (left, top, width, height) = box, other
        across = min(x + w, left + width) - max(x, left)
        down = min(y + h, top + height) - max(y, top)
        both = max(across, 0) * max(down, 0)
        return both / (w * h + width * height - both)

    best = max(range(len(found.faces)), key=lambda i: shared(found.faces[i].box), default=None)
    return best if best is not None and shared(found.faces[best].box) >= _SAME_PLACE else None


def _box(raw: RawBox, found: FaceResult) -> Box:
    """The part of a found box that lies in the picture: a finder's may reach past its edge."""
    x, y, w, h = raw
    left, top = min(max(x, 0), found.width), min(max(y, 0), found.height)
    right, bottom = min(max(x + w, left), found.width), min(max(y + h, top), found.height)
    return Box(left / found.width, top / found.height,
               (right - left) / found.width, (bottom - top) / found.height)


def names_only(
    key: MediumKey, named: Collection[str], *, found: Collection[str] = (),
    confirmed: str | None = None,
) -> tuple[Mark, ...]:
    """A mark without a place for each of `named` but the `found`. Its id holds only its turn among
    all of them, never a person, so that it is the same whether or not the picture was looked at.
    `confirmed` is who looks, when they said that this picture shows them."""
    return tuple(Mark(_id(key, n=n), "confirmed" if person == confirmed else "recognised",
                      person, None)
                 for n, person in enumerate(sorted(named)) if person not in found)


def _given(
    faces: Sequence[Face], references: Mapping[str, Sequence[Reference]], people: Collection[str],
    matcher: str, *, only_sure: bool,
) -> dict[int, str]:
    """Which face `decide` gives to which of `people` by its index; a possible one if asked."""
    # Only its person is told a possible one, so what they claimed elsewhere may say it.
    held = [ref if only_sure else replace(ref, confirmed=False)
            for person in people for ref in references.get(person, ())]
    return {
        answer.faces[0][1]: answer.nearest.person
        for answer in decide(faces, held, MatcherSettings(matcher=matcher))
        if answer.nearest is not None and (answer.verdict == "sure" or not only_sure)
    }


def _state(recognised: str | None, maybe: bool, confirmed: str | None) -> MarkState:
    if recognised is not None:
        return "confirmed" if recognised == confirmed else "recognised"
    return "maybe_you" if maybe else "unnamed"


def place(
    key: MediumKey, found: FaceResult, faces: Sequence[Face], *, named: Collection[str],
    viewer: str | None, references: Mapping[str, Sequence[Reference]], alone: bool,
    told: Mapping[str, Face],
) -> tuple[tuple[Mark, ...], bool]:
    """The marks of a picture and whether every comparison could be made. The post names `named`,
    and may show them elsewhere unless `alone`. A possible match is told `viewer`, if anyone. `told`
    is the face that a person said is theirs."""
    matcher = found.fingerprint
    # Only the named are compared for everybody: another's references, there or not, would move
    # who is nearest to a face, and so tell that Nora knows one she may not name.
    held = {person: [ref for ref in references.get(person, ()) if ref.face.matcher == matcher]
            for person in (*named, *([viewer] if viewer else ()))}
    # Sure only: the post naming somebody does not make a face a little like theirs their own.
    recognised = _given(faces, held, named, matcher, only_sure=True)
    # A person's own word outranks a likeness, and everybody is told it as if it were one.
    said = {told[person].index: person for person in sorted(set(named) & set(told))
            if told[person].matcher == matcher and told[person].index < len(faces)}
    recognised = {i: p for i, p in recognised.items()
                  if i not in said and p not in said.values()} | said
    confirmed = viewer if viewer in named and viewer in told else None
    own = [viewer] if viewer and viewer not in recognised.values() else []
    rest = [face for face in faces if face.index not in recognised]
    maybe = _given(rest, held, own, matcher, only_sure=False)
    marks = tuple(Mark(
        _id(key, f=index, b=list(face.box)),
        _state(recognised.get(index), index in maybe, confirmed),
        recognised.get(index) or maybe.get(index), _box(face.box, found),
    ) for index, face in enumerate(found.faces))
    if alone:
        marks += names_only(key, named, found=recognised.values(), confirmed=confirmed)
    # Nobody is compared with numbers another matcher made. Somebody named has some, so none that
    # can be compared is a comparison not made; the person looking may truly have none.
    compared = all(held[person] for person in named) and all(
        len(held[person]) == len(references.get(person, ())) for person in own)
    return marks, not found.truncated and (compared or not faces)
