"""Composition root for the oneshot session probe."""

from nora.infra.social.session_probe.__main__ import main
from nora.infra.version import VersionManifest
from nora.obs.bootstrap import bootstrap
from nora.obs.logging import setup_logging

if __name__ == "__main__":
    setup_logging(level="INFO", secrets=[])
    entry = VersionManifest().current().entry
    with bootstrap("nora-session-probe", host_release=entry.version if entry else ""):
        raise SystemExit(main())
