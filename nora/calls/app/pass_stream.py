"""What the call host and the main process tell each other over the one line that is open as long as
a live call (docs/design/voice/live-call.md): text messages only, for sound never comes this way.
Either side knows the other is gone when the line is."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from nora.calls.app.page_stream import (
    MAX_PICTURE_CHARS,
    FaceName,
    Faces,
    InView,
    LineId,
    NameRefused,
    Word,
)

#: The private door's address of it.
PASSES_PATH = "/v1/voice/live-passes"
#: One picture, or one line's words, and the message around it.
MAX_HOST_BYTES = MAX_PICTURE_CHARS + 1024
#: The context a call begins with, or what one look found.
MAX_PASS_BYTES = 2_000_000
MAX_WORDS = 6000


#: The look she hands a request on with: code gives it to the speech model beside the pass's own.
CALL_REQUEST = "call_request"


class _Told(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OnBehalf(_Told):
    """What the public door tells the call host before anything the page says: whose call it is."""

    type: Literal["on_behalf"] = "on_behalf"
    person: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Open(_Told):
    """The first message: whose call this is."""

    type: Literal["open"] = "open"
    person: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Said(_Told):
    """The words of one line so far. The first of a line begins it."""

    type: Literal["said"] = "said"
    line: LineId
    by: Literal["person", "nora"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_WORDS)]
    camera: bool | None = Field(
        None, description="Whether the camera was on when these words came; null for not known.")


class HeardSoFar(_Told):
    """What was heard until now of a line of hers that still sounds."""

    type: Literal["heard_so_far"] = "heard_so_far"
    line: LineId
    text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_WORDS)]


class LineEnded(_Told):
    """A line is over."""

    type: Literal["line_ended"] = "line_ended"
    line: LineId
    text: Annotated[str, StringConstraints(max_length=MAX_WORDS)] | None = Field(
        description="What was really said, where that is less than its words so far.")
    cut_off: bool
    heard: bool = Field(description="Whether any of it was heard.")


class LookUp(_Told):
    """The speech model asks for one of its looks."""

    type: Literal["look_up"] = "look_up"
    id: LineId
    name: Annotated[str, StringConstraints(max_length=64)]
    arguments: dict[str, Any]


class DropLook(_Told):
    """The speech model took the question back."""

    type: Literal["drop_look"] = "drop_look"
    id: LineId


class Request(_Told):
    """What the person asked for that a call cannot do itself, in her words."""

    type: Literal["request"] = "request"
    id: LineId
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Seen(_Told):
    """The newest picture of the camera, by a number that no other of this call has."""

    type: Literal["seen"] = "seen"
    number: Annotated[int, Field(ge=1)]
    jpeg: Annotated[str, StringConstraints(min_length=4, max_length=MAX_PICTURE_CHARS)]


class Unseen(_Told):
    """The camera went off."""

    type: Literal["unseen"] = "unseen"


class OwnFace(_Told):
    """The person said that the one in view whom she does not know is they themselves."""

    type: Literal["own_face"] = "own_face"


class FaceNamed(_Told):
    """The person said who the one with this number is, whom she does not know."""

    type: Literal["face_named"] = "face_named"
    number: Annotated[int, Field(ge=1)]
    name: FaceName


class Spent(_Told):
    """What the speech model says one answer took; None where it does not say."""

    type: Literal["spent"] = "spent"
    input_tokens: Annotated[int, Field(ge=0)] | None = None
    output_tokens: Annotated[int, Field(ge=0)] | None = None


FromHost = Annotated[
    Open | Said | HeardSoFar | LineEnded | LookUp | DropLook | Request | Seen | Unseen | OwnFace
    | FaceNamed | Spent,
    Field(discriminator="type")]
FROM_HOST: TypeAdapter[FromHost] = TypeAdapter(FromHost)


class LookOffered(BaseModel):
    """A look the speech model may ask for."""

    name: str
    description: str
    parameters: dict[str, Any]


class PassOpened(BaseModel):
    """The live pass is open: what the speech model begins with."""

    type: Literal["pass_opened"] = "pass_opened"
    instructions: str
    looks: list[LookOffered]
    knows_faces: bool = Field(description="Whether pictures are wanted here.")


class Refused(BaseModel):
    """There is no call."""

    type: Literal["refused"] = "refused"
    reason: Literal["denied", "unavailable"]


class Read(BaseModel):
    """The words of a line of hers were read so far and may be heard."""

    type: Literal["read"] = "read"
    line: LineId


class StopLine(BaseModel):
    """The words of a line of hers may not be said: its sound stops."""

    type: Literal["stop_line"] = "stop_line"
    line: LineId


class LookAnswer(BaseModel):
    """What became of a look: `said` for the speech model, `words` for the page."""

    type: Literal["look_answer"] = "look_answer"
    id: LineId
    outcome: Literal["found", "nothing", "unavailable"]
    said: str
    words: list[Word]


class LookShown(BaseModel):
    """Some of what she looks for, for the page, before the look is made."""

    type: Literal["look_shown"] = "look_shown"
    id: LineId
    words: list[Word]


class RequestState(BaseModel):
    """Where a request stands, and once it is answered what she wrote."""

    type: Literal["request_state"] = "request_state"
    id: LineId
    state: Literal["waiting", "answered", "failed"]
    text: str | None = None


class PeopleInView(BaseModel):
    """Who is in view now, for the page and in words for the speech model."""

    type: Literal["people_in_view"] = "people_in_view"
    view: InView
    said: str


class PictureFaces(BaseModel):
    """The faces of the picture that came with this number, to mark it and for the page."""

    type: Literal["picture_faces"] = "picture_faces"
    number: int
    faces: Faces


class PassEnded(BaseModel):
    """The main process ended the call."""

    type: Literal["pass_ended"] = "pass_ended"
    reason: Literal["replaced", "stopped", "unavailable"]


FromPass = Annotated[
    PassOpened | Refused | Read | StopLine | LookAnswer | LookShown | RequestState | PeopleInView
    | PictureFaces | NameRefused | PassEnded,
    Field(discriminator="type")]
FROM_PASS: TypeAdapter[FromPass] = TypeAdapter(FromPass)
