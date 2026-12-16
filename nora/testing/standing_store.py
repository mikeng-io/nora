"""Store Standing values to enforce the body ceiling and key them by platform and conversation so
repeated writes replace the same row as SQL upsert does."""

from __future__ import annotations

from nora.domain.standing import STANDING_BODY_CEILING_CHARS, Standing


class InMemoryStandingStore:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], Standing] = {}

    async def read(
        self, *, platform: str, conversation_id: str
    ) -> Standing | None:
        return self._rows.get((platform, conversation_id))

    async def write(self, *, standing: Standing, source: str = "fold") -> None:
        """Recheck the ceiling for writers bypassing construction. PostgreSQL btrim removes only
        spaces while strip rejects all-whitespace bodies including tabs. This stricter refusal is
        safe and unreachable through normal construction."""
        if (
            not standing.body.strip()
            or len(standing.body) > STANDING_BODY_CEILING_CHARS
        ):
            raise ValueError(
                f"standing_body_fits_the_ceiling_check: body is "
                f"{len(standing.body)} characters"
            )
        if standing.fold_count < 0:
            raise ValueError("standing_fold_count_is_not_negative_check")
        # The domain working-set limit already matches SQL, so storing Standing objects enforces it.
        self._rows[(standing.platform, standing.conversation_id)] = standing
