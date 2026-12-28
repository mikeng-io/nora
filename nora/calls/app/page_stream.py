"""What the page of a live call and Nora tell each other while it lasts (docs/design/voice/
live-call.md): sound as bare samples in binary messages, and everything else as one of these in a
text message. The public door passes them on and the call host reads and writes them."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

#: Samples a second, 16 bits each, one channel, the low byte first.
PAGE_RATE, NORA_RATE = 16_000, 24_000
#: The most of one binary message from the page: a second of sound.
MAX_SOUND_BYTES = 2 * PAGE_RATE
#: One picture as base64 says it, and the message around it.
MAX_PICTURE_CHARS = 400_000
MAX_TEXT_BYTES = MAX_PICTURE_CHARS + 1024

LineId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]
Word = Annotated[str, StringConstraints(max_length=48)]
#: A name and nothing that the line of who is in view is built with, or it could say more than one.
FaceName = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=40,
    pattern="^[\\w '\u2019.\u00b7-]*[^\\W\\d_][\\w '\u2019.\u00b7-]*$")]


class _FromPage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Picture(_FromPage):
    """The newest picture of the camera, at most one a second."""

    type: Literal["picture"]
    jpeg: Annotated[str, StringConstraints(
        min_length=4, max_length=MAX_PICTURE_CHARS, pattern=r"^[A-Za-z0-9+/]+={0,2}$")] = Field(
        description="A JPEG in base64, its longer side at most 768 pixels.")


class CameraOff(_FromPage):
    """The camera went off, so who was in view is past."""

    type: Literal["camera_off"]


class ThatsMe(_FromPage):
    """The person says that the one in view whom she does not know is they themselves."""

    type: Literal["thats_me"]


class NameFace(_FromPage):
    """The person says who one in view is whom she does not know. It holds for this call."""

    type: Literal["name_face"]
    number: Annotated[int, Field(ge=1, description="The face's number in `faces`.")]
    name: FaceName


class Heard(_FromPage):
    """How much of one of her lines came out of the device, told when it ends or is cut off."""

    type: Literal["heard"]
    line: LineId
    ms: Annotated[int, Field(ge=0, le=3_600_000)]


class Stay(_FromPage):
    """The person pressed to keep a call that was about to end for being quiet."""

    type: Literal["stay"]


class HangUp(_FromPage):
    """The person ends the call."""

    type: Literal["hang_up"]


FromPage = Annotated[
    Picture | CameraOff | ThatsMe | NameFace | Heard | Stay | HangUp,
    Field(discriminator="type")]
FROM_PAGE: TypeAdapter[FromPage] = TypeAdapter(FromPage)


class Opened(BaseModel):
    """She is on the line: the page may send sound from now on."""

    type: Literal["opened"] = "opened"


class Speaking(BaseModel):
    """Whether the person is heard speaking. While it is true her own sound has stopped."""

    type: Literal["speaking"] = "speaking"
    on: bool


class Line(BaseModel):
    """What one of the two said, from its first words to its end. Each message carries the whole
    text so far. Sound that follows a line of hers belongs to it."""

    type: Literal["line"] = "line"
    id: LineId
    by: Literal["person", "nora"]
    text: str
    state: Literal["open", "settled", "cut_off"]


class Stop(BaseModel):
    """Stop her sound now and forget what has not been played."""

    type: Literal["stop"] = "stop"


class Looking(BaseModel):
    """She is looking something up."""

    type: Literal["looking"] = "looking"
    id: LineId
    words: list[Word] = Field(description="Some of what she looks for. Empty shows a plain step.")


class Looked(BaseModel):
    """A look ended."""

    type: Literal["looked"] = "looked"
    id: LineId
    outcome: Literal["found", "nothing", "unavailable"]
    words: list[Word] = Field(description="Some of what she found that the person may see.")


class InView(BaseModel):
    """Who the camera shows, by name as far as she knows them."""

    type: Literal["in_view"] = "in_view"
    status: Literal["ok", "unavailable"]
    names: list[str]
    others: int = Field(ge=0, description="How many more she does not know.")
    may_be_you: bool = Field(
        description="Whether `thats_me` can be said now: one is in view whom she does not know, "
                    "and the person themselves she does not see.")


class FaceInView(BaseModel):
    """One face of the newest picture, with what she measured of it."""

    number: int = Field(description="Stays with the face for as long as it is followed.")
    name: str | None = Field(description="Null for somebody she does not know.")
    by_caller: bool = Field(
        description="Whether the name is only what `name_face` said, which can be said anew.")
    box: tuple[float, float, float, float] = Field(
        description="Left, top, width and height, as shares of the picture as it was sent.")
    joined: Literal["likeness", "place", "new"] = Field(
        description="How it was found to be the face of the picture before: it looks like it, or "
                    "it is too turned to compare and is where that was.")
    pictures: int = Field(ge=1, description="In how many pictures it was seen.")
    steady: float | None = Field(description="How like it is to what it was, 1 at most.")
    likeness: float | None = Field(
        description="How like it is to the nearest picture of the one it is named as; null "
                    "without a name.")
    score: float = Field(description="How sure it is that this is a face, 0 to 1.")
    turn: float = Field(description="How far it is turned: 0 facing, about 0.5 in profile.")
    sharpness: float
    size: int = Field(description="Its shorter side in pixels.")


class Faces(BaseModel):
    """The faces of one picture as they are followed. The next one replaces it."""

    type: Literal["faces"] = "faces"
    faces: list[FaceInView]
    took_seconds: float = Field(description="How long finding and comparing them took.")


class NameRefused(BaseModel):
    """What `name_face` said is not taken."""

    type: Literal["name_refused"] = "name_refused"
    reason: Literal["member", "unavailable"] = Field(
        description="`member`: somebody of the unit is called so, and only their own consent has "
                    "her know them by face.")


class Asked(BaseModel):
    """Something the call cannot do itself, which she sees to beside it and answers in writing."""

    type: Literal["asked"] = "asked"
    id: LineId
    state: Literal["waiting", "answered", "failed"]


class Quiet(BaseModel):
    """The call is about to end because nobody speaks; null once somebody did."""

    type: Literal["quiet"] = "quiet"
    ends_in_seconds: int | None


class Ended(BaseModel):
    """The call is over; nothing follows."""

    type: Literal["ended"] = "ended"
    reason: Literal["hung_up", "quiet", "too_long", "replaced", "stopped", "unavailable"] = Field(
        description="`stopped`: something kept her from speaking on. `replaced`: the person "
                    "began another. `unavailable`: she could not be reached, or the line was lost.")


ToPage = Annotated[
    Opened | Speaking | Line | Stop | Looking | Looked | InView | Faces | NameRefused | Asked
    | Quiet | Ended,
    Field(discriminator="type")]
TO_PAGE: TypeAdapter[ToPage] = TypeAdapter(ToPage)
