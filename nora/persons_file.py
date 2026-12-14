"""`identity.toml`'s on-disk shape — the pydantic layer, and nothing else.

Split out of `nora.persons` for size. The seam is a real one either way:
validating the FILE FORMAT is a separate job from building and serving the
reverse index, and only `load_persons` needs both.

Nothing here is public. `nora.persons` is still the only import site.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .domain.identity import (
    ACCOUNT_LABEL_KEY,
    DISPLAY_NAME_KIND,
    id_kinds,
    metadata_keys,
)

# A person_id is used verbatim as a key in every store, so one alphabet.
_PERSON_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")

# The platform sub-table names `_PersonEntry` accepts, in the order the reverse
# index is built — every platform with a declared kind vocabulary.
PLATFORM_FIELDS: tuple[str, ...] = (
    "signal", "telegram", "discord", "whatsapp", "instagram", "life360", "steam",
)


def _check_account(platform: str, account: dict[str, str | int]) -> None:
    """Validate keys against the platform's identifier vocabulary."""
    allowed = id_kinds(platform)
    metadata = metadata_keys(platform)
    matchable = 0
    for kind in account:
        if kind == ACCOUNT_LABEL_KEY or kind in metadata:
            continue                      # non-matchable: label, or life360 circle_id
        if kind == DISPLAY_NAME_KIND:
            raise ValueError(
                f"{platform}.{DISPLAY_NAME_KIND} is never matchable "
                "(docs/design/people/identity.md) — display names "
                "are user-controlled and spoofable; they are shown to the "
                "operator, never used to resolve a sender to a person"
            )
        if kind not in allowed:
            raise ValueError(
                f"{platform}.{kind!r} is not a valid id kind "
                f"(docs/design/people/identity.md); expected one of {sorted(allowed)}"
            )
        matchable += 1
    if not matchable:
        # A label alone cannot resolve an account and would give a false impression of coverage.
        raise ValueError(
            f"the {platform} account {account.get(ACCOUNT_LABEL_KEY, '')!r} "
            f"lists no matchable id — give it at least one of "
            f"{sorted(allowed)}, or remove the block"
        )


class _PersonEntry(BaseModel):
    """Check each platform's account blocks against its own identifier vocabulary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    # Keep conversational aliases out of the identity index so nicknames cannot authenticate
    # accounts.
    aliases: list[str] = Field(default_factory=list)
    # Fold prior IDs into one subject so renaming cannot fragment presence history. Declared by
    # the operator, never inferred.
    former_person_ids: list[str] = Field(default_factory=list)
    # False excludes every account from social polling across networks.
    social: bool = True
    suspended: bool = Field(default=False, strict=True)
    # One block represents one account and its identifier kinds. Labels never participate in
    # matching. The leaf stays `str | int` so a list value fails at startup, not as a dead key.
    signal: list[dict[str, str | int]] | None = None
    telegram: list[dict[str, str | int]] | None = None
    discord: list[dict[str, str | int]] | None = None
    whatsapp: list[dict[str, str | int]] | None = None
    # Distinguish messaging fbid from public igid even when both identify one account. `username`
    # is metadata, never matchable, because a handle can be renamed.
    instagram: list[dict[str, str | int]] | None = None
    # Keep Life360 member identity separate from the circle it belongs to.
    life360: list[dict[str, str | int]] | None = None
    steam: list[dict[str, str | int]] | None = None
    # Accept the platforms shorthand only to report which account shape is required.
    platforms: dict[str, str | int] | None = None

    @field_validator("platforms")
    @classmethod
    def _reject_old_shorthand(cls, value: dict[str, str | int] | None) -> None:
        if value is not None:
            raise ValueError(
                "the old `[persons.<id>.platforms]` shorthand (one id per "
                "platform) is no longer supported (docs/design/people/identity.md) — "
                "use one typed table per platform instead, e.g. "
                '`[persons.<id>.signal]` with `phone = "…"` / `uuid = "…"` '
                "keys; see docs/operations/identity-preview.toml for the target "
                "shape. (`username` is accepted but never matched on — it "
                "cannot be a block's only id.)"
            )
        return None

    @model_validator(mode="before")
    @classmethod
    def _reject_single_table_form(cls, data: Any) -> Any:
        """Explain the required account array because the generic list error omits its shape."""
        if not isinstance(data, dict):
            return data
        for platform in PLATFORM_FIELDS:
            if isinstance(data.get(platform), dict):
                raise ValueError(
                    f"`[persons.<id>.{platform}]` is now an array of tables, "
                    f"one per ACCOUNT — write `[[persons.<id>.{platform}]]` "
                    "(double brackets). A person may hold several accounts on "
                    "one platform (a dual-SIM personal/work pair, a second "
                    "Discord), and they all resolve to the same person_id and "
                    "share one person (A2). List that account's id "
                    "forms inside the block; see "
                    "docs/operations/identity-preview.toml."
                )
        return data

    @model_validator(mode="after")
    def _check_accounts(self) -> _PersonEntry:
        """Validate all declared platforms through one vocabulary."""
        for platform in PLATFORM_FIELDS:
            accounts = getattr(self, platform) or ()
            for account in accounts:
                _check_account(platform, account)
            if len(accounts) < 2:
                continue
            # A second, independent tripwire on the silent copy-paste failure
            # in `load_persons`: it makes the operator look at the block he
            # just duplicated.
            labels = [str(a.get(ACCOUNT_LABEL_KEY, "")).strip() for a in accounts]
            if not all(labels):
                raise ValueError(
                    f"{platform} has {len(accounts)} accounts, so each needs a "
                    f'`{ACCOUNT_LABEL_KEY} = "…"` naming it (e.g. "personal", '
                    '"business"). It is never matched on — it is what '
                    "`nora persons pending` prints back to you."
                )
            if len(set(labels)) != len(labels):
                raise ValueError(
                    f"{platform} accounts have duplicate "
                    f"{ACCOUNT_LABEL_KEY}s {sorted(labels)} — give each one a "
                    "distinct name, or you cannot tell them apart in "
                    "`nora persons pending`"
                )
        return self


class _PersonsFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    persons: dict[str, _PersonEntry] = Field(default_factory=dict)

    @field_validator("persons")
    @classmethod
    def _check_person_ids(
        cls, value: dict[str, _PersonEntry]
    ) -> dict[str, _PersonEntry]:
        for person_id in value:
            if not _PERSON_ID_RE.match(person_id):
                raise ValueError(
                    f"person_id {person_id!r} must match ^[a-zA-Z0-9_-]+$ "
                    "(it is used verbatim as a key in every store)"
                )
        return value
