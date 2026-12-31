"""The fake binding store's part that holds whether social accounts are read."""

from __future__ import annotations

from collections.abc import Collection


class FakeSocialChoices:
    """The choice under each id by itself; an id that is not in `social` has none."""

    social: dict[str, bool]
    #: The choices alone cannot be read; `down` takes the whole store away.
    choices_down = False

    def _up(self) -> None: ...

    async def social_choices(self, person_ids: Collection[str]) -> dict[str, bool]:
        self._up()
        if self.choices_down:
            raise RuntimeError("down")
        return {one: self.social[one] for one in person_ids if one in self.social}

    async def set_social(
        self, person_ids: Collection[str], *, reading: bool, set_by: str,
    ) -> None:
        self._up()
        self.social.update(dict.fromkeys(person_ids, reading))
