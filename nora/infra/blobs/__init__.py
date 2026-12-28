"""Store blobs by content. Check all references before deletion because an audit record can
still need bytes no media row names. Bytes go when they are due, as a story frame's are, or with
the unit whose rows alone name them; every other blob is kept.
"""

from nora.infra.blobs.filesystem import FilesystemBlobStore
from nora.infra.blobs.rustfs import RustfsBlobStore

__all__ = ["FilesystemBlobStore", "RustfsBlobStore"]
