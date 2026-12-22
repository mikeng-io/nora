"""Recognition's counters, as name, help and labels. None names a person or a picture."""

from __future__ import annotations

RECOGNITION_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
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
)
