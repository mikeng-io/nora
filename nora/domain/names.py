"""When two names are the same name."""

# Keep the literal quote variants because replacing ambiguous characters would change which
# Cantonese names match.
_WRAPPERS = "「」『』《》〈〉“”‘’\"'()（）[]【】 \t　"  # noqa: RUF001


def name_key(name: str) -> str:
    """The one normalisation both sides of a name match go through."""
    return " ".join(str(name).strip(_WRAPPERS).split()).casefold()
