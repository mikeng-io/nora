"""The words a fact's attribute is said in: one closed list, so that one thing has one word.

Adding a word is one line here. It needs no migration: a word that is not here is stored as
`other`, so what was stored before a word was added stays readable."""

from __future__ import annotations

from typing import Final

OTHER: Final = "other"
#: What can be said of any subject. A person's constraint is "no meat", a release's "only after the
#: client agrees"; a group has a status as a project has.
CORE: Final = ("alias", "location", "role", "date", "status", "constraint", "instruction")
#: Only what the core cannot say, by the kind of subject. Who belongs to whom, and what to whom,
#: is no attribute: it connects two subjects.
BY_SUBJECT: Final[dict[str, tuple[str, ...]]] = {
    "person": ("home", "work", "education", "birthday", "gender", "languages"),
}
ATTRIBUTES: Final = tuple(dict.fromkeys((
    *CORE, *(word for words in BY_SUBJECT.values() for word in words), OTHER,
)))


def known_attribute(word: object) -> str | None:
    """The stored word for what a writer gave: itself, `other` for an unknown one, None for none."""
    text = word.strip().lower() if isinstance(word, str) else ""
    return (text if text in ATTRIBUTES else OTHER) if text else None
