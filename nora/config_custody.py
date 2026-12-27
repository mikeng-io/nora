"""`[custody]`: where the keys lie that seal the outside credentials given to Nora, and which key a
provider is called with (docs/design/system/connections.md)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, PrivateAttr, model_validator

from nora.domain.connections import OutsideKey
from nora.secret import read

#: Gives the key of a service that was given one here, or None where it keeps none.
GivenKeys = Callable[[str], OutsideKey | None]


class CustodyConfig(BaseModel):
    """Off while empty: no credential is taken here, and the host's files hold them all. Only the
    main process may read the files; the public door seals with `public_key`, which is no secret."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # What a sealed value is bound to besides its place. It never changes: nothing opens under
    # another.
    instance: str = ""
    # The public half of the master key, as `nora auth master-key` prints it.
    public_key: str = ""
    master_key_file: Path | None = None
    # The one before, while the credentials are locked anew.
    former_key_file: Path | None = None

    @model_validator(mode="after")
    def _whole(self) -> CustodyConfig:
        named = (bool(self.instance.strip()), bool(self.public_key),
                 self.master_key_file is not None)
        if any(named) and not all(named):
            raise ValueError("[custody] needs instance, public_key and master_key_file")
        if self.former_key_file is not None and not all(named):
            raise ValueError("[custody] former_key_file goes with a master_key_file")
        return self

    @property
    def on(self) -> bool:
        return self.master_key_file is not None


class OutsideKeys(BaseModel):
    """The part of the settings that says which key each provider is called with."""

    custody: CustodyConfig = CustodyConfig()
    _secret_path: Path = PrivateAttr(default=Path("secret.toml"))
    _credentials: dict[str, str] | None = PrivateAttr(default=None)
    _given: GivenKeys | None = PrivateAttr(default=None)

    @property
    def credentials(self) -> dict[str, str]:
        values = self._credentials if self._credentials is not None else read(self._secret_path)
        return {**values, **os.environ}

    def use_given_keys(self, given: GivenKeys) -> None:
        """The running Nora's own word on the keys she was given."""
        self._given = given

    def key_for(self, service: str, at_host: str) -> OutsideKey:
        """The key the host holds; else the one given here, asked for at each call; else empty."""
        if at_host:
            return at_host
        return (None if self._given is None else self._given(service)) or ""
