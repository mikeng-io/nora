"""What was made of social media, read and recognised: counters as name, help and labels. None
names a person or a picture."""

from __future__ import annotations

from nora.domain.social_stream import PERCEPTION_OUTCOMES, PERCEPTION_SOURCES

PERCEPTION_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("nora_perception_total",
     "Items whose media a perception pass took up, by source ("
     + " / ".join(PERCEPTION_SOURCES) + ") and outcome (" + " / ".join(PERCEPTION_OUTCOMES)
     + "). capped is an item left unperceived because a unit's daily cap was spent; it is tried "
     "again on a later day, as is unavailable. failed is never read again (a permanent reason, or "
     "its third failed read).", ("source", "outcome")),
    ("nora_recognition_looks_total",
     "Looks for faces in a social item: found, nothing_found, or unavailable where any of it "
     "could not be looked at.", ("outcome",)),
    ("nora_recognition_faces_total",
     "Faces found in social items, and per unit those surely someone's (sure) and all others "
     "(not_named, possible and unknown together).", ("answer",)),
    ("nora_recognition_people_total",
     "People a learning run learned, or why it did not.", ("outcome",)),
    ("nora_recognition_runs_total",
     "Learning runs: complete, stopped_early, unavailable or failed.", ("outcome",)),
    ("nora_small_copies_total",
     "Small copies of held pictures and videos, by outcome: made; failed (tried again, a few "
     "times); impossible (the original gives none).", ("outcome",)),
    ("nora_clean_films_total",
     "Clean films of videos sent in shared rooms, by the same outcomes; without one a video stays "
     "a still.", ("outcome",)),
)
